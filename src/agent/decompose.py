"""步骤① 拆条（decompose）：把每条入组/排除条款解析为「检索意图」（LLM）。

输出 Intent（见 state.py）：table / search_terms / code_system / time_window /
value_filter / units / numeric_only / aggregate。
结构化的 time_window / predicate 字段（若协议提供）作为提示一并给出，但最终以 text 为准。
"""
from __future__ import annotations

from typing import Any, Optional

from .llm import LLMClient, parse_json
from .state import Criterion, Intent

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

TASK_MARK = "任务类型: decompose"

_SYSTEM = "你是临床研究入组预筛系统的条款拆解器。只输出一个 JSON 对象，不要解释、不要 Markdown。"

_TEMPLATE = """{mark}

请把下面这条临床研究条款解析为对病历数据库的检索意图。

【可用表】
- patients(patient_id, birthdate, deathdate, gender, race, ethnicity, marital_status)
- encounters(encounter_id, patient_id, start, stop, encounter_class, code, description)
- conditions(condition_id, patient_id, encounter_id, start, stop, code, description)
- medications(medication_id, patient_id, encounter_id, start, stop, code, description)
- procedures(procedure_id, patient_id, encounter_id, start, stop, code, description)
- observations(observation_id, patient_id, encounter_id, date, category, code, description, value, value_numeric, units, value_type)
- immunizations(immunization_id, patient_id, encounter_id, date, code, description)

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
- "search_terms": 用于查术语表的概念词数组（英文优先）。不需要编码（如年龄、性别）时输出 []。
- "code_system": "SNOMED-CT" | "RxNorm" | "LOINC" | "CVX" | null（诊断=SNOMED-CT，用药=RxNorm，检验=LOINC，疫苗=CVX）
- "time_window": {{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}} 或 null（从 text 中解析具体日期）
- "value_filter": {{"op":">="|">"|"<="|"<"|"=","value":数值,"unit":"单位"}} 或 null
- "units": 条款中写明的单位（如 "mm[Hg]"、"%"，没有则 null）
- "numeric_only": true 表示要求数值型记录（否则 false）
- "aggregate": "any"（存在至少一条）| "latest"（最新一条）| "all" | null

【示例】
条款 "年龄 ≥ 18 岁"（category=demographic）
-> {{"table":"patients","search_terms":[],"code_system":null,"time_window":null,"value_filter":{{"op":">=","value":18,"unit":"year"}},"units":null,"numeric_only":false,"aggregate":null}}
条款 "2025-01-01 至 2025-12-31 至少一条数值型 HbA1c < 7.5%"
-> {{"table":"observations","search_terms":["hemoglobin a1c"],"code_system":"LOINC","time_window":{{"start":"2025-01-01","end":"2025-12-31"}},"value_filter":{{"op":"<","value":7.5,"unit":"%"}},"units":"%","numeric_only":true,"aggregate":"any"}}
条款 "确诊 2 型糖尿病"
-> {{"table":"conditions","search_terms":["diabetes mellitus type 2"],"code_system":"SNOMED-CT","time_window":null,"value_filter":null,"units":null,"numeric_only":false,"aggregate":"any"}}
"""


def _prompt(criterion: Criterion, protocol: dict) -> str:
    others = "\n".join(
        f"- {c['criterion_id']} ({c.get('kind')}, {c.get('category')}): {c.get('text')}"
        for c in protocol.get("criteria", [])
        if c.get("criterion_id") != criterion.criterion_id
    ) or "（无）"
    return _TEMPLATE.format(
        mark=TASK_MARK,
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
    return {"op": op, "value": v.get("value"), "unit": v.get("unit")}


def decompose_criterion(criterion: Criterion, protocol: dict, llm: LLMClient) -> Intent:
    """调用 LLM 拆解一条条款；返回 Intent（解析失败时重试一次）。"""
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _prompt(criterion, protocol)},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=300)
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
    # A two-measurement predicate cannot be evaluated from one latest row.
    # Keep the protocol's structured predicate authoritative on this point.
    if (criterion.predicate or {}).get("field") in ("last_two_mean", "latest_vs_previous"):
        agg = "all"
    return Intent(
        criterion_id=criterion.criterion_id,
        table=_norm_table(data.get("table"), fallback_table),
        search_terms=terms,
        code_system=cs,
        time_window=_norm_tw(data.get("time_window")),
        value_filter=_norm_filter(data.get("value_filter")),
        units=(str(data.get("units")).strip() if data.get("units") else None),
        numeric_only=bool(data.get("numeric_only")),
        aggregate=agg,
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
