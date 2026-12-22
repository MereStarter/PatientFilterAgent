"""步骤① 拆条（decompose）：把每条入组/排除条款解析为「检索意图」（LLM）。

输出 Intent（见 state.py）：table / search_terms / code_system / time_window /
value_filter / units / numeric_only / aggregate / predicate。
结构化的 time_window / predicate 字段（若协议提供）作为提示一并给出，但最终以 text 为准；
**text-only 协议**（不提供结构化字段、也不写编码）则完全依赖本步从 text 解析出
predicate / time_window / search_terms，再由术语表落地编码。
"""
from __future__ import annotations

from typing import Any, Optional

from .llm import LLMClient, parse_json
from .state import Criterion, Intent
from .units import normalize_unit

TABLES = (
    "patients", "encounters", "conditions", "medications",
    "procedures", "observations", "immunizations",
)
CODE_SYSTEMS = ("SNOMED-CT", "RxNorm", "LOINC", "CVX")
CATEGORY_TABLE = {
    "demographic": "patients",
    "condition": "conditions",
    "medication": "medications",
    "observation": "observations",
    "procedure": "procedures",
    "temporal": "encounters",
}
PRED_FIELDS = (
    "age", "value_numeric", "last_two_mean", "latest_vs_previous",
    "value", "encounter_class",
)
NUMERIC_FIELDS = ("age", "value_numeric", "last_two_mean", "latest_vs_previous")
PRED_OPS = (">=", ">", "<=", "<", "=")

TASK_MARK = "任务类型: decompose"

_SYSTEM = "你是临床研究入组预筛系统的条款拆解器。只输出一个 JSON 对象，不要解释、不要 Markdown。"

_TEMPLATE = """{mark}

请把下面这条临床研究条款解析为对病历数据库的检索意图与判定谓词。

【可用表】
- patients(patient_id, birthdate, deathdate, gender, race, ethnicity, marital_status)
- encounters(encounter_id, patient_id, start, stop, encounter_class, code, description)
- conditions(condition_id, patient_id, encounter_id, start, stop, code, description)
- medications(medication_id, patient_id, encounter_id, start, stop, code, description)
- procedures(procedure_id, patient_id, encounter_id, start, stop, code, description)
- observations(observation_id, patient_id, encounter_id, date, category, code, description, value, value_numeric, units, value_type)
- immunizations(immunization_id, patient_id, encounter_id, date, code, description)

【筛查基准日】
as_of: {as_of}（条款里的相对时间，如“筛查前 3 年内”“近 3 年”“截至筛查日”，一律据此换算为具体日期）

【当前条款】
criterion_id: {cid}
kind: {kind}
category: {category}
text: {text}
结构化提示（仅参考，可能为空）：time_window={tw}；predicate={pred}

【同一协议的其他条款（用于理解“上述/该时间窗”等指代）】
{others}

【输出 JSON 字段】
- "table": 该条款最需要查询的表名（上面之一；年龄/性别/存活 用 patients）
- "search_terms": 用于查术语表的概念词数组（英文优先，也接受中文常用词）。不需要编码（如年龄、性别）时输出 []。
- "code_system": "SNOMED-CT" | "RxNorm" | "LOINC" | "CVX" | null（诊断=SNOMED-CT，用药=RxNorm，检验=LOINC，疫苗=CVX）
- "time_window": {{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}} 或 null（从 text 中解析具体日期；相对时间按 as_of 换算）
- "value_filter": {{"op":">="|">"|"<="|"<"|"=","value":数值或字符串,"unit":"单位"}} 或 null（供 SQL 检索用）
- "units": 条款中写明的单位（按数据库写法：血压 "mm[Hg]"，BMI "kg/m2"，百分比 "%"；没有则 null）
- "numeric_only": true 表示要求数值型记录（否则 false）
- "aggregate": "any"（存在至少一条）| "latest"（最新一条）| "all"（多条都要，如最近两次均值）| null
- "predicate": 该条款用于**最终裁决**的比较谓词；没有可比较的数值/年龄/文本时输出 null：
  {{"field": "age" | "value_numeric" | "last_two_mean" | "latest_vs_previous" | "value" | "encounter_class",
    "op": ">=" | ">" | "<=" | "<" | "=", "value": 数值或字符串, "unit": 单位或 null}}
  * 年龄比较 → field="age", unit="year"
  * “最新一次某数值指标”与阈值比较 → field="value_numeric"
  * “最近两次测量的平均值” → field="last_two_mean"； “最近一次与前一次的差” → field="latest_vs_previous"
  * “最新一次文本回答为某字符串”（如主要保险回答为 Medicare）→ field="value", op="=", value="Medicare", unit=null（并令 aggregate="latest"）
  * 就诊类型（急诊/住院等 encounter_class）→ field="encounter_class", op="=", value="emergency"/"inpatient", unit=null；table="encounters"，search_terms=[]，code_system=null，aggregate="any"
  * 仅判断“是否存在某诊断/处方/操作记录” → predicate=null
  * 单位按数据库写法："mm[Hg]"、"kg/m2"、"%"

【示例】
条款 "年龄 ≥ 18 岁"（category=demographic）
-> {{"table":"patients","search_terms":[],"code_system":null,"time_window":null,"value_filter":{{"op":">=","value":18,"unit":"year"}},"units":null,"numeric_only":false,"aggregate":null,"predicate":{{"field":"age","op":">=","value":18,"unit":"year"}}}}
条款 "2025-01-01 至 2025-12-31 至少一条数值型 HbA1c < 7.5%"
-> {{"table":"observations","search_terms":["hemoglobin a1c"],"code_system":"LOINC","time_window":{{"start":"2025-01-01","end":"2025-12-31"}},"value_filter":{{"op":"<","value":7.5,"unit":"%"}},"units":"%","numeric_only":true,"aggregate":"any","predicate":{{"field":"value_numeric","op":"<","value":7.5,"unit":"%"}}}}
条款 "2025-01-01 至 2025-12-31 最新一次收缩压 ≥ 140 mmHg"
-> {{"table":"observations","search_terms":["systolic blood pressure"],"code_system":"LOINC","time_window":{{"start":"2025-01-01","end":"2025-12-31"}},"value_filter":{{"op":">=","value":140,"unit":"mm[Hg]"}},"units":"mm[Hg]","numeric_only":true,"aggregate":"latest","predicate":{{"field":"value_numeric","op":">=","value":140,"unit":"mm[Hg]"}}}}
条款 "2025-01-01 至 2025-12-31 最近一次主要保险调查的回答为 Medicare（患者自报）"
-> {{"table":"observations","search_terms":["primary insurance"],"code_system":"LOINC","time_window":{{"start":"2025-01-01","end":"2025-12-31"}},"value_filter":null,"units":null,"numeric_only":false,"aggregate":"latest","predicate":{{"field":"value","op":"=","value":"Medicare","unit":null}}}}
条款 "确诊 2 型糖尿病"
-> {{"table":"conditions","search_terms":["diabetes mellitus type 2"],"code_system":"SNOMED-CT","time_window":null,"value_filter":null,"units":null,"numeric_only":false,"aggregate":"any","predicate":null}}
条款 "2023-12-15 至 2026-12-15 至少两次数值型收缩压（mmHg），按日期、记录编号从新到旧取最近两次，平均值不低于 130 mmHg"
-> {{"table":"observations","search_terms":["systolic blood pressure"],"code_system":"LOINC","time_window":{{"start":"2023-12-15","end":"2026-12-15"}},"value_filter":{{"op":">=","value":130,"unit":"mm[Hg]"}},"units":"mm[Hg]","numeric_only":true,"aggregate":"all","predicate":{{"field":"last_two_mean","op":">=","value":130,"unit":"mm[Hg]"}}}}
条款 "2024-12-15 至 2026-12-15 有至少一次急诊就诊记录（就诊类型 encounter_class 为 emergency）"
-> {{"table":"encounters","search_terms":[],"code_system":null,"time_window":{{"start":"2024-12-15","end":"2026-12-15"}},"value_filter":null,"units":null,"numeric_only":false,"aggregate":"any","predicate":{{"field":"encounter_class","op":"=","value":"emergency","unit":null}}}}
"""


def _prompt(criterion: Criterion, protocol: dict) -> str:
    others = "\n".join(
        f"- {c['criterion_id']} ({c.get('kind')}, {c.get('category')}): {c.get('text')}"
        for c in protocol.get("criteria", [])
        if c.get("criterion_id") != criterion.criterion_id
    ) or "（无）"
    return _TEMPLATE.format(
        mark=TASK_MARK,
        as_of=protocol.get("as_of") or "（协议未给出；按条款文本中的具体日期）",
        cid=criterion.criterion_id,
        kind=criterion.kind,
        category=criterion.category,
        text=criterion.text,
        tw=criterion.time_window,
        pred=criterion.predicate,
        others=others,
    )


def _norm_table(v: Any, fallback: str) -> str:
    s = str(v or "").strip()
    return s if s in TABLES else fallback


def _norm_tw(v: Any) -> Optional[dict]:
    if not isinstance(v, dict):
        return None
    out = {k: v.get(k) for k in ("start", "end") if v.get(k)}
    return out or None


def _norm_filter(v: Any) -> Optional[dict]:
    if not isinstance(v, dict):
        return None
    op = v.get("op")
    if op not in (">=", ">", "<=", "<", "="):
        return None
    return {"op": op, "value": v.get("value"), "unit": normalize_unit(v.get("unit"))}


def norm_predicate(v: Any, fallback_unit: Optional[str] = None) -> Optional[dict]:
    """校验并规范化模型给出的 predicate；不合法返回 None。"""
    if not isinstance(v, dict):
        return None
    field = v.get("field")
    if field not in PRED_FIELDS:
        return None
    op = v.get("op")
    if op not in PRED_OPS:
        return None
    value = v.get("value")
    if field in NUMERIC_FIELDS:
        if isinstance(value, bool) or value is None:
            return None
        if not isinstance(value, (int, float)):
            try:
                value = float(str(value))
            except (TypeError, ValueError):
                return None
        unit = v.get("unit")
        if field == "age":
            unit = "year"
        else:
            unit = normalize_unit(unit) or fallback_unit
        out = {"field": field, "op": op, "value": value, "unit": unit}
    else:  # value / encounter_class：字符串比较
        if not isinstance(value, str) or not value.strip():
            return None
        out = {"field": field, "op": "=", "value": value.strip()}
    return out


def predicate_from_value_filter(criterion: Criterion, vf: Optional[dict],
                                units: Optional[str]) -> Optional[dict]:
    """模型没给 predicate 时，用 value_filter 兜底（仅 demographic/observation）。"""
    if not vf or criterion.category not in ("demographic", "observation"):
        return None
    op, value = vf.get("op"), vf.get("value")
    unit = normalize_unit(vf.get("unit")) or units
    if criterion.category == "demographic":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return {"field": "age", "op": op, "value": value, "unit": "year"}
    if op == "=" and isinstance(value, str) and value.strip():
        return {"field": "value", "op": "=", "value": value.strip()}
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return {"field": "value_numeric", "op": op, "value": value, "unit": unit}


def decompose_criterion(criterion: Criterion, protocol: dict, llm: LLMClient) -> Intent:
    """调用 LLM 拆解一条条款；返回 Intent（解析失败时重试一次）。"""
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _prompt(criterion, protocol)},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=400)
            if isinstance(data, dict):
                break
        except (ValueError, KeyError):
            messages.append({"role": "user", "content": "只输出一个 JSON 对象，不要任何其他文字。"})
    if not isinstance(data, dict):
        data = {}

    fallback_table = CATEGORY_TABLE.get(criterion.category, "observations")
    cs = data.get("code_system")
    if cs not in CODE_SYSTEMS:
        cs = None
    terms = data.get("search_terms") or []
    if isinstance(terms, str):
        terms = [terms]
    terms = [str(t).strip() for t in terms if str(t).strip()]
    if (criterion.predicate or {}).get("field") == "encounter_class":
        # encounter_class is a literal column value, not a terminology code.
        terms = []
        cs = None
    agg = data.get("aggregate")
    if agg not in ("any", "latest", "all"):
        agg = None
    units = normalize_unit(data.get("units")) if data.get("units") else None
    vf = _norm_filter(data.get("value_filter"))
    pred = norm_predicate(data.get("predicate"), fallback_unit=units)
    if pred is None:
        pred = predicate_from_value_filter(criterion, vf, units)
    # A two-measurement predicate cannot be evaluated from one latest row.
    # Keep the protocol's structured predicate authoritative on this point.
    structured_field = (criterion.predicate or {}).get("field")
    if structured_field in ("last_two_mean", "latest_vs_previous"):
        agg = "all"
        if pred is None:
            pred = dict(criterion.predicate)
    if pred and pred.get("field") in ("last_two_mean", "latest_vs_previous"):
        agg = "all"
    return Intent(
        criterion_id=criterion.criterion_id,
        table=_norm_table(data.get("table"), fallback_table),
        search_terms=terms,
        code_system=cs,
        time_window=_norm_tw(data.get("time_window")),
        value_filter=vf,
        units=units,
        numeric_only=bool(data.get("numeric_only")),
        aggregate=agg,
        predicate=pred,
    )


def decompose_protocol(protocol: dict, llm: LLMClient) -> list[Intent]:
    """对协议的全部条款拆条（一次调用/条款）。"""
    out: list[Intent] = []
    for raw in protocol["criteria"]:
        crit = Criterion(
            criterion_id=raw["criterion_id"],
            kind=raw["kind"],
            category=raw["category"],
            text=raw["text"],
            time_window=raw.get("time_window"),
            predicate=raw.get("predicate"),
        )
        out.append(decompose_criterion(crit, protocol, llm))
    return out
