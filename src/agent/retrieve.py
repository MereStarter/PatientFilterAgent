"""步骤③ 检索（retrieve）：条款 → 只读 SQL → 证据行。

- LLM 负责生成 SQL（prompt 给表结构、编码、时间窗、阈值与示例）。
- 执行走 ``Database.query(sql, params={"patient_id": pid})``（只读护栏 + LIMIT + 超时）。
- 覆盖门需要知道「哪些编码/表已经查过」：从实际执行的 SQL 文本 + 结果反推。
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Optional

from .llm import LLMClient
from .state import Concept, Criterion, Evidence, Intent
from ..tools.db import Database
from ..tools.sql_guard import SqlGuardError, validate

TABLES = (
    "patients", "encounters", "conditions", "medications",
    "procedures", "observations", "immunizations",
)
PK = {
    "patients": "patient_id",
    "encounters": "encounter_id",
    "conditions": "condition_id",
    "medications": "medication_id",
    "procedures": "procedure_id",
    "observations": "observation_id",
    "immunizations": "immunization_id",
}

TASK_MARK = "任务类型: sql"
_SYSTEM = "你是临床研究预筛系统的 SQL 生成助手。只输出一个 JSON 对象，不要解释、不要 Markdown。"

_TEMPLATE = """{mark}

请为下面这条临床研究条款生成一条只读 SQLite SELECT 查询，只输出 JSON：{{"sql": "..."}}

【严格规则】
- 只能是一条 SELECT 语句；禁止 INSERT/UPDATE/DELETE/DDL、分号多语句、注释
- 必须包含患者过滤：patients 表用 WHERE patient_id = :patient_id；其他表同样用 patient_id = :patient_id
- 判断需要的列必须全部出现在 SELECT 中（如 birthdate/deathdate、date、value_numeric、units、code、description、observation_id 等）
- 目标编码用 code IN ('...')；条款写明单位时加 units = '...'；要求数值型时加 value_numeric IS NOT NULL
- 条款写明时间窗时用 date BETWEEN 'start' AND 'end'（conditions 用 start 列）
- aggregate=latest 时：WHERE 中【不要】加入 value_filter 的阈值/取值比较（如 value_numeric >= 140 或 value = 'Medicare'）；只按 code/units/时间窗过滤，然后 ORDER BY date DESC, observation_id DESC LIMIT 1；比较留给裁决步骤。否则会取到「更早的合格记录」误当最新
- aggregate=any 时：可以把 value_filter 的阈值写进 WHERE（也允许不加，交给裁决）
- 条款要求“最近两次”的均值或变化时：不在 WHERE 中套数值阈值；按 date DESC, observation_id DESC 排序并 LIMIT 2，返回两条原始测量供裁决
- 示例里的日期/编码/数值只是示意，必须换成本条款的实际值

【当前条款】
criterion_id: {cid}
kind: {kind}
text: {text}
table: {table}
codes: {codes}
time_window: {tw}
value_filter: {vf}
units: {units}
numeric_only: {num}
aggregate: {agg}

【表结构】
{columns}

【示例】
1) 年龄≥18且存活（patients；日期请换成本条款的参考日期）:
{{"sql":"SELECT patient_id, birthdate, deathdate, CAST((julianday('2024-01-01') - julianday(birthdate))/365.25 AS INTEGER) AS age, CASE WHEN deathdate IS NULL OR deathdate > '2024-01-01' THEN 1 ELSE 0 END AS alive FROM patients WHERE patient_id = :patient_id"}}
2) 时间窗内至少一条满足阈值的数值观察（observations）:
{{"sql":"SELECT observation_id, date, code, description, value, value_numeric, units FROM observations WHERE patient_id = :patient_id AND code IN ('4548-4') AND value_numeric IS NOT NULL AND value_numeric < 7.5 AND date BETWEEN '2024-01-01' AND '2024-12-31' ORDER BY date DESC, observation_id DESC"}}
3) 时间窗内最新一条数值观察（observations；同日按 observation_id 最大）:
{{"sql":"SELECT observation_id, date, code, description, value, value_numeric, units FROM observations WHERE patient_id = :patient_id AND code IN ('4548-4') AND units = '%' AND value_numeric IS NOT NULL AND date BETWEEN '2024-01-01' AND '2024-12-31' ORDER BY date DESC, observation_id DESC LIMIT 1"}}
"""


def _schema_text(schema: dict, table: str) -> str:
    for t in schema.get("tables", []):
        if t["name"] == table:
            return ", ".join(c["name"] for c in t["columns"])
    return "(unknown table)"


def build_sql_prompt(criterion: Criterion, intent: Intent, concept: Concept, schema: dict) -> str:
    codes = [f"{c}({sys_})" for c, sys_ in concept.codes]
    return _TEMPLATE.format(
        mark=TASK_MARK,
        cid=criterion.criterion_id,
        kind=criterion.kind,
        text=criterion.text,
        table=intent.table,
        codes=", ".join(codes) if codes else "[]",
        tw=intent.time_window,
        vf=intent.value_filter,
        units=intent.units,
        num=str(bool(intent.numeric_only)).lower(),
        agg=intent.aggregate,
        columns=_schema_text(schema, intent.table),
    )


def validate_generated_sql(sql: str, intent: Intent, criterion: Criterion | None = None) -> str:
    """结构化查询规格的业务层校验：返回错误描述（空串=通过）。

    校验项：患者过滤、JOIN 连接键（跨患者连接）、时间窗、单位、聚合方式。
    - 必须包含 `patient_id = :patient_id`；
    - 若有多表 JOIN，每个 JOIN 的 ON 必须包含 patient_id 等值（防跨患者连接）；
    - 条款有时间窗且 intent 已解析出起止日 → SQL 必须含这两个日期；
    - 条款/意图要求单位 → SQL 必须有 units 过滤；
    - aggregate=latest：不得把 value_filter 阈值写进 WHERE；必须 ORDER BY ... LIMIT 1；
    - last_two_mean / latest_vs_previous：不得在 WHERE 按 value_numeric 阈值过滤；必须 ORDER BY date DESC, observation_id DESC LIMIT 2。
    """
    if not re.search(r"\bpatient_id\s*=\s*:patient_id\b", sql, re.IGNORECASE):
        return "SQL 必须包含患者过滤 patient_id = :patient_id"

    # 跨患者连接：每个 JOIN 的 ON 条件必须把两边 patient_id 关联起来（或限制到 :patient_id）
    for m in _JOIN_RE.finditer(sql):
        on = m.group(1).lower()
        linked = (re.search(r"patient_id\s*=\s*(?:\w+\.)?patient_id\b", on)
                  or re.search(r"patient_id\s*=\s*:patient_id\b", on))
        if not linked:
            return "JOIN 的 ON 条件缺少 patient_id 等值关联，可能跨患者连接"

    tw = (criterion.time_window if criterion else None) or intent.time_window
    if isinstance(tw, dict) and tw.get("start") and tw.get("end") and intent.table != "patients":
        if str(tw["start"]) not in sql or str(tw["end"]) not in sql:
            return f"SQL 缺少条款时间窗过滤（应包含 {tw['start']} 与 {tw['end']}）"

    unit = (intent.units or
            ((criterion.predicate or {}).get("unit") if criterion else None))
    if unit and intent.table == "observations":
        if "units" not in sql.lower() or str(unit) not in sql:
            return f"SQL 缺少单位过滤 units = '{unit}'"

    if criterion and (criterion.predicate or {}).get("field") in ("last_two_mean", "latest_vs_previous"):
        if re.search(r"value_numeric\s*(>=|<=|>|<|=)\s*[0-9.]+", sql, re.IGNORECASE):
            return "最近两次聚合不能先在 WHERE 中按数值阈值过滤"
        if not re.search(r"\bLIMIT\s+2\b", sql, re.IGNORECASE) or not re.search(
            r"order\s+by\s+date\s+desc\s*,\s*observation_id\s+desc", sql, re.IGNORECASE
        ):
            return "最近两次聚合必须 ORDER BY date DESC, observation_id DESC LIMIT 2"
    if intent.aggregate == "latest":
        m = re.search(r"value_numeric\s*(>=|<=|>|<|=)\s*[0-9.]+", sql)
        if m and intent.value_filter:
            return (
                "aggregate=latest 的 SQL 不应在 WHERE 里包含 value_numeric 阈值比较"
                "（阈值由裁决步骤判断，否则会取到更早的合格记录误当最新）"
            )
        if (intent.value_filter or {}).get("op") == "=" and isinstance((intent.value_filter or {}).get("value"), str):
            if re.search(r"\bvalue\s*(?:=|LIKE)\s*['\"]", sql, re.IGNORECASE):
                return (
                    "aggregate=latest 的 SQL 不应在 WHERE 里把文本取值写死过滤"
                    "（比较由裁决步骤判断，否则会取到更早的合格记录误当最新）"
                )
        if not re.search(r"\bLIMIT\s+1\b", sql, re.IGNORECASE) or not re.search(
            r"\border\s+by\b", sql, re.IGNORECASE
        ):
            return "aggregate=latest 的 SQL 必须带 ORDER BY date DESC, observation_id DESC LIMIT 1"
    return ""


def generate_sql(criterion: Criterion, intent: Intent, concept: Concept,
                 schema: dict, llm: LLMClient, max_attempts: int = 2,
                 feedback: str = "") -> tuple[str, str]:
    """让 LLM 生成 SQL；校验单语句只读 + 必须含 patient_id 过滤；失败重试。"""
    user = build_sql_prompt(criterion, intent, concept, schema)
    if feedback:
        user += f"\n\n上一次生成失败：{feedback}。请修正后重新生成，只输出 JSON。"
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": user},
    ]
    last_err = ""
    for _ in range(max_attempts):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=400)
        except ValueError:
            data = None
        sql = ""
        if isinstance(data, dict):
            sql = str(data.get("sql") or "").strip()
        if not sql:
            messages.append({"role": "user", "content": "只输出 JSON：{\"sql\": \"...\"}"})
            continue
        try:
            validate(sql)
        except SqlGuardError as e:
            last_err = f"SQL 不合法：{e}"
            messages.append({"role": "user", "content": f"{last_err}。请重写为单条只读 SELECT，只输出 JSON。"})
            continue
        if "patient_id" not in sql.lower():
            last_err = "SQL 缺少 patient_id 过滤"
            messages.append({"role": "user", "content": "必须包含 WHERE patient_id = :patient_id。请重写，只输出 JSON。"})
            continue
        biz_err = validate_generated_sql(sql, intent, criterion)
        if biz_err:
            last_err = biz_err
            messages.append({"role": "user", "content": f"{biz_err}。请修正后只输出 JSON。"})
            continue
        return sql, ""
    raise ValueError(f"SQL generation failed for {criterion.criterion_id}: {last_err}")


def run_sql(db: Database, sql: str, patient_id: str) -> dict:
    """执行 SQL（带 :patient_id 参数；无占位符则直查）。"""
    params = {"patient_id": patient_id} if ":patient_id" in sql else None
    try:
        return db.query(sql, params=params)
    except sqlite3.Error as e:
        raise ValueError(f"SQL execution error: {e}; sql={sql[:200]}") from e


def tables_in_sql(sql: str) -> set[str]:
    found = set()
    low = sql.lower()
    for t in TABLES:
        if re.search(r"\b" + t + r"\b", low):
            found.add(t)
    return found


_CODE_IN_RE = re.compile(r"\bcode\s+IN\s*\(([^)]*)\)", re.IGNORECASE)
_CODE_EQ_RE = re.compile(r"\bcode\s*=\s*'([^']*)'", re.IGNORECASE)
_JOIN_RE = re.compile(
    r"\bJOIN\s+\w+(?:\s+(?:AS\s+)?\w+)?\s+ON\s+(.*?)"
    r"(?=\b(?:JOIN|WHERE|GROUP|ORDER|LIMIT|LEFT|INNER|RIGHT|OUTER|UNION)\b|$)",
    re.IGNORECASE | re.DOTALL,
)


def _active_code_filters(sql: str) -> set[str]:
    """仅提取真正用于过滤的编码（code IN (...) / code = '...'）；SELECT 列表里的字符串不算。"""
    active: set[str] = set()
    for m in _CODE_IN_RE.finditer(sql):
        active.update(re.findall(r"'([^']*)'", m.group(1)))
    for m in _CODE_EQ_RE.finditer(sql):
        active.add(m.group(1))
    return active


def codes_in_sql(sql: str, concept: Concept) -> set[tuple[str, str]]:
    """覆盖账本的 codes_searched：只统计在过滤条件（IN / =）中出现的编码。"""
    active = _active_code_filters(sql)
    out: set[tuple[str, str]] = set()
    for code, cs in concept.codes:
        if code in active:
            out.add((code, cs))
    return out


def rows_to_evidence(
    criterion_id: str, intent: Intent, concept: Concept, columns: list[str],
    rows: list[list], sql: str,
) -> list[Evidence]:
    """把查询结果行转成 Evidence 列表。"""
    out: list[Evidence] = []
    pk = PK.get(intent.table, "patient_id")
    cs_by_code = {c: cs for c, cs in concept.codes}
    for row in rows:
        m = dict(zip(columns, row))
        code = m.get("code")
        out.append(Evidence(
            criterion_id=criterion_id,
            table=intent.table,
            description=str(m.get("description") or ""),
            query=sql,
            row_ref=f"{intent.table}.{pk}={m.get(pk)}",
            code=(str(code) if code is not None else None),
            code_system=cs_by_code.get(str(code)) if code is not None else None,
            value=(str(m.get("value")) if m.get("value") is not None else None),
            value_numeric=(float(m["value_numeric"]) if isinstance(m.get("value_numeric"), (int, float)) else None),
            units=(str(m.get("units")) if m.get("units") is not None else None),
            date=(m.get("date") or m.get("start") or None),
            extra=dict(m),
        ))
    return out


# ---------------------------------------------------------------------------
# 覆盖门回退用：确定性补查 SQL（把缺的编码补进查询）
# ---------------------------------------------------------------------------

def supplemental_sql(intent: Intent, missing_codes: list[tuple[str, str]]) -> Optional[str]:
    """给定缺失编码，构造一条确定性补查 SQL（用于覆盖门回退）。"""
    if not missing_codes:
        return None
    codes = ",".join("'" + c.replace("'", "''") + "'" for c, _ in missing_codes)
    t = intent.table
    tw = intent.time_window or {}
    dcol = "date" if t in ("observations", "immunizations") else "start"
    where = [f"patient_id = :patient_id", f"code IN ({codes})"]
    if t == "observations":
        if intent.numeric_only:
            where.append("value_numeric IS NOT NULL")
        if intent.units:
            where.append("units = '" + intent.units.replace("'", "''") + "'")
        if intent.value_filter and intent.aggregate != "latest":
            vf = intent.value_filter
            op = vf.get("op", "=")
            val = vf.get("value")
            if isinstance(val, (int, float)):
                where.append(f"value_numeric {op} {val}")
    if tw.get("start"):
        where.append(f"{dcol} >= '{tw['start']}'")
    if tw.get("end"):
        where.append(f"{dcol} <= '{tw['end']}'")
    cols = {
        "observations": "observation_id, date, code, description, value, value_numeric, units",
        "conditions": "condition_id, start, stop, code, description",
        "medications": "medication_id, start, stop, code, description",
        "procedures": "procedure_id, start, stop, code, description",
        "immunizations": "immunization_id, date, code, description",
        "encounters": "encounter_id, start, stop, code, description",
    }.get(t)
    if cols is None:
        return None
    order = " ORDER BY date DESC, observation_id DESC" if t == "observations" else ""
    limit = " LIMIT 1" if t == "observations" and intent.aggregate == "latest" else ""
    return f"SELECT {cols} FROM {t} WHERE " + " AND ".join(where) + order + limit
