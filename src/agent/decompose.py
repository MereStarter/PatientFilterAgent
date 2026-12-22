"""步骤① 拆条（decompose）：把每条入组/排除条款解析为「检索意图」与可执行逻辑树（LLM）。

输出 Intent（见 state.py）：table / search_terms / code_system / time_window /
value_filter / units / numeric_only / aggregate / predicate / logic。
- 兼容旧版单谓词条款：`logic` 为单叶节点（或由旧字段回退构造）；
- 复合条款（AND/OR、区间、洗脱期、活动诊断等）由 `logic` 逻辑树表达，叶节点各自携带
  检索意图/谓词/时间窗；确定性裁决器逐叶裁决后组合（见 notes.py / logic 处理）；
- 相对时间窗（“筛选前 12 个月 / 90 天 / 8 周 / 4 周 / 6 个月”）由程序按 as_of 精确换算并覆盖
  LLM 结果，避免模型日期算术误差；
- 年龄区间、条件活动状态、药物洗脱/稳定用药等语义即使 LLM 未给出，也按条款文本做确定性补全。
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any, Optional

from .llm import LLMClient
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
    "age", "value_numeric", "value_numeric_any", "last_two_mean",
    "latest_vs_previous", "value", "encounter_class",
    "condition_any", "condition_active",
    "medication_washout", "medication_stable",
)
NUMERIC_FIELDS = (
    "age", "value_numeric", "value_numeric_any", "last_two_mean",
    "latest_vs_previous",
)
CONDITION_FIELDS = ("condition_any", "condition_active")
MED_FIELDS = ("medication_washout", "medication_stable")
PRED_OPS = (">=", ">", "<=", "<", "=")

TASK_MARK = "任务类型: decompose"

_SYSTEM = "你是临床研究入组预筛系统的条款拆解器。只输出一个 JSON 对象，不要解释、不要 Markdown。"

_TEMPLATE = """{mark}

请把下面这条临床研究条款解析为对病历的**可执行判定逻辑树**（logic）与兼容的检索字段。

【可用表】
- patients(patient_id, birthdate, deathdate, gender, race, ethnicity, marital_status)
- encounters(encounter_id, patient_id, start, stop, encounter_class, code, description)
- conditions(condition_id, patient_id, encounter_id, start, stop, code, description)
- medications(medication_id, patient_id, encounter_id, start, stop, code, description)
- procedures(procedure_id, patient_id, encounter_id, start, stop, code, description)
- observations(observation_id, patient_id, encounter_id, date, category, code, description, value, value_numeric, units, value_type)
- immunizations(immunization_id, patient_id, encounter_id, date, code, description)

【筛查基准日】
as_of: {as_of}（相对时间会由程序按此精确换算；你也可以在 time_window 中给出 YYYY-MM-DD）

【当前条款】
criterion_id: {cid}
kind: {kind}
category: {category}
text: {text}
结构化提示（仅参考，可能为空）：time_window={tw}；predicate={pred}

【同一协议的其他条款（用于理解“上述/该时间窗”等指代）】
{others}

【输出 JSON 字段】
1) "logic": 该条款的完整判定逻辑树（**每条条款都必须输出**；单条件也输出一个叶节点）：
   - 叶节点：{{"type":"leaf","label":"简短中文说明",
       "category":"demographic|observation|condition|medication|temporal",
       "table":"patients|observations|conditions|medications|encounters",
       "search_terms":["概念词，英文优先"],"code_system":"LOINC|SNOMED-CT|RxNorm|CVX"|null,
       "predicate":{{...}}, "time_window":{{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}}|null,
       "units":"mm[Hg]|kg/m2|%"|null,"aggregate":"any|latest|all"|null,"numeric_only":true|false}}
   - 组合节点：{{"op":"AND"|"OR","children":[叶节点或组合节点, ...]}}
   - predicate 必须是下面之一（每片叶子一个原子判定，不要把“且/或”塞进一个 predicate）：
     * 年龄：{{"field":"age","op":">="|">"|"<="|"<"|"=","value":数值,"unit":"year"}}
     * 时间窗内最新一条数值观察与阈值比较：{{"field":"value_numeric","op":"...","value":数值,"unit":"单位"}}
     * 时间窗内**任一条**数值观察满足阈值（如“任一次≥180”）：{{"field":"value_numeric_any",...}}
     * 时间窗内最近两次**不同日期**测量的平均值：{{"field":"last_two_mean",...}}
     * 时间窗内最近两次**不同日期**的最新值减前一次：{{"field":"latest_vs_previous",...}}
       （“最近一次不低于前一次/未下降” → op=">=", value=0）
     * 最新一条文本观察等值：{{"field":"value","op":"=","value":"Medicare","unit":null}}
     * 曾有/目前有诊断：{{"field":"condition_any"}}（忽略是否结束）
     * 筛选时仍有效的诊断（已开始且尚未结束/结束日≥筛选日）：{{"field":"condition_active"}}
     * 药物洗脱（筛选时仍用药或停药不足 N 周）：{{"field":"medication_washout","weeks":N}}
       语义：有处方且(无停药日或停药日>cutoff) → met；有处方但均已停满 → expired；完全没有处方 → not_met
     * 稳定用药（筛选前至少 N 周已有处方且覆盖到筛选日）：{{"field":"medication_stable","min_weeks":N,"must_cover_as_of":true}}
     * 就诊类型：{{"field":"encounter_class","op":"=","value":"emergency"|"inpatient","unit":null}}
   - 区间（如年龄 25–75 岁、BMI 18.5–35）必须拆成两个叶子再 AND（age>=25 AND age<=75；BMI>=18.5 AND BMI<=35）；
   - “A 且 B/两项均须满足” → AND；“A 或 B/两种情况满足其一/或者” → OR；
   - 高血压诊断等概念用 search_terms:["essential hypertension"] / ["hypertension"]，code_system:"SNOMED-CT"；
     收缩压 search_terms:["systolic blood pressure"]，LOINC；BMI search_terms:["body mass index","BMI"]，LOINC；
     主要保险 search_terms:["primary insurance"]，LOINC；减重药按药名（phentermine、orlistat 等）RxNorm。
2) 兼容字段（SQL 模式与旧版工具使用；若为复合条款，填其中最主要内容或 null 均可）：
   "table","search_terms","code_system","time_window","value_filter","units","numeric_only","aggregate","predicate"

【示例】
条款 "年龄为 25 至 75 周岁（含两端）"
-> {{"logic":{{"op":"AND","children":[
   {{"type":"leaf","label":"age>=25","category":"demographic","table":"patients","search_terms":[],"code_system":null,"predicate":{{"field":"age","op":">=","value":25,"unit":"year"}},"time_window":null,"units":null,"aggregate":null,"numeric_only":false}},
   {{"type":"leaf","label":"age<=75","category":"demographic","table":"patients","search_terms":[],"code_system":null,"predicate":{{"field":"age","op":"<=","value":75,"unit":"year"}},"time_window":null,"units":null,"aggregate":null,"numeric_only":false}}]}},
   "table":"patients","search_terms":[],"code_system":null,"time_window":null,"value_filter":null,"units":null,"numeric_only":false,"aggregate":null,"predicate":{{"field":"age","op":">=","value":25,"unit":"year"}}}}
条款 "筛选前 12 个月内最近一次 BMI 达到 30；或者 BMI 达到 27 但低于 30，且病历中有已记录的高血压诊断"
-> {{"logic":{{"op":"OR","children":[
   {{"type":"leaf","label":"BMI>=30","category":"observation","table":"observations","search_terms":["body mass index","BMI"],"code_system":"LOINC","predicate":{{"field":"value_numeric","op":">=","value":30,"unit":"kg/m2"}},"time_window":{{"start":"2025-12-15","end":"2026-12-15"}},"units":"kg/m2","aggregate":"latest","numeric_only":true}},
   {{"op":"AND","children":[
     {{"type":"leaf","label":"BMI>=27","category":"observation","table":"observations","search_terms":["body mass index","BMI"],"code_system":"LOINC","predicate":{{"field":"value_numeric","op":">=","value":27,"unit":"kg/m2"}},"time_window":{{"start":"2025-12-15","end":"2026-12-15"}},"units":"kg/m2","aggregate":"latest","numeric_only":true}},
     {{"type":"leaf","label":"BMI<30","category":"observation","table":"observations","search_terms":["body mass index","BMI"],"code_system":"LOINC","predicate":{{"field":"value_numeric","op":"<","value":30,"unit":"kg/m2"}},"time_window":{{"start":"2025-12-15","end":"2026-12-15"}},"units":"kg/m2","aggregate":"latest","numeric_only":true}},
     {{"type":"leaf","label":"高血压诊断","category":"condition","table":"conditions","search_terms":["essential hypertension","hypertension"],"code_system":"SNOMED-CT","predicate":{{"field":"condition_any"}},"time_window":null,"units":null,"aggregate":"any","numeric_only":false}}]}}]}},
   "table":"observations","search_terms":["body mass index"],"code_system":"LOINC","time_window":{{"start":"2025-12-15","end":"2026-12-15"}},"value_filter":{{"op":">=","value":27,"unit":"kg/m2"}},"units":"kg/m2","numeric_only":true,"aggregate":"latest","predicate":{{"field":"value_numeric","op":">=","value":27,"unit":"kg/m2"}}}}
条款 "筛选前 8 周内仍使用或曾新开具 lisinopril；若已停用，停药至筛选日不足 8 周也命中本排除条件"
-> {{"logic":{{"type":"leaf","label":"lisinopril 洗脱<8周","category":"medication","table":"medications","search_terms":["lisinopril"],"code_system":"RxNorm","predicate":{{"field":"medication_washout","weeks":8}},"time_window":{{"start":"2026-10-20","end":"2026-12-15"}},"units":null,"aggregate":"any","numeric_only":false}},
   "table":"medications","search_terms":["lisinopril"],"code_system":"RxNorm","time_window":{{"start":"2026-10-20","end":"2026-12-15"}},"value_filter":null,"units":null,"numeric_only":false,"aggregate":"any","predicate":null}}
条款 "筛选时病历有明确记录、且尚未标记结束的原发性高血压诊断"
-> {{"logic":{{"type":"leaf","label":"活动性原发高血压","category":"condition","table":"conditions","search_terms":["essential hypertension"],"code_system":"SNOMED-CT","predicate":{{"field":"condition_active"}},"time_window":null,"units":null,"aggregate":"any","numeric_only":false}},
   "table":"conditions","search_terms":["essential hypertension"],"code_system":"SNOMED-CT","time_window":null,"value_filter":null,"units":null,"numeric_only":false,"aggregate":"any","predicate":null}}
"""


# ---------------------------------------------------------------------------
# 确定性辅助：相对时间窗 / 年龄区间 / 语义补全
# ---------------------------------------------------------------------------

_REL_MONTHS = re.compile(r"筛选前\s*(?:至少\s*)?(\d+)\s*个月")
_REL_WEEKS = re.compile(r"筛选前\s*(?:至少\s*)?(\d+)\s*周")
_REL_DAYS = re.compile(r"筛选前\s*(?:至少\s*)?(\d+)\s*天")


def _sub_months(d: date, months: int) -> date:
    year = d.year
    month = d.month - months
    while month <= 0:
        month += 12
        year -= 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def relative_window_from_text(text: str, as_of: str) -> Optional[dict]:
    """从条款文本解析相对时间窗（优先月 > 周 > 天），按 as_of 精确换算。

    口径见 docs/REALISTIC_PROTOCOLS_V2.md：
    12 个月 = 减 12 个日历月；90 天 = 减 90 天；8/12/4 周 = 减 7/14/… 天。
    """
    try:
        ref = date.fromisoformat(str(as_of)[:10])
    except ValueError:
        return None
    t = str(text or "")
    m = _REL_MONTHS.search(t)
    if m:
        return {"start": _sub_months(ref, int(m.group(1))).isoformat(), "end": ref.isoformat()}
    m = _REL_DAYS.search(t)
    if m:
        return {"start": (ref - timedelta(days=int(m.group(1)))).isoformat(),
                "end": ref.isoformat()}
    m = _REL_WEEKS.search(t)
    if m:
        return {"start": (ref - timedelta(weeks=int(m.group(1)))).isoformat(),
                "end": ref.isoformat()}
    return None


_AGE_RANGE = re.compile(r"(\d+)\s*至\s*(\d+)\s*周?岁")
_AGE_ATLEAST = re.compile(r"(?:年龄)?至少\s*(\d+)\s*周?岁")
_AGE_OVER = re.compile(r"(?:年龄)?超过\s*(\d+)\s*周?岁")


def age_logic_from_text(text: str) -> Optional[dict]:
    """把纯年龄条款文本解析为确定性逻辑树（区间→AND 两叶）。"""
    t = str(text or "")
    m = _AGE_RANGE.search(t)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return {"op": "AND", "children": [
            _age_leaf(">=", lo, f"age>={lo}"),
            _age_leaf("<=", hi, f"age<={hi}"),
        ]}
    m = _AGE_ATLEAST.search(t)
    if m:
        n = int(m.group(1))
        return _age_leaf(">=", n, f"age>={n}")
    m = _AGE_OVER.search(t)
    if m:
        n = int(m.group(1))
        return _age_leaf(">", n, f"age>{n}")
    return None


def _age_leaf(op: str, value: int, label: str) -> dict:
    return {"type": "leaf", "label": label, "category": "demographic",
            "table": "patients", "search_terms": [], "code_system": None,
            "time_window": None, "units": None, "aggregate": None,
            "numeric_only": False,
            "predicate": {"field": "age", "op": op, "value": value, "unit": "year"}}


def _prompt(criterion: Criterion, protocol: dict) -> str:
    others = "\n".join(
        f"- {c['criterion_id']} ({c.get('kind')}, {c.get('category')}): {c.get('text')}"
        for c in protocol.get("criteria", [])
        if c.get("criterion_id") != criterion.criterion_id
    ) or "（无）"
    return _TEMPLATE.format(
        mark=TASK_MARK,
        as_of=protocol.get("as_of") or "2026-12-15",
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
    start, end = v.get("start"), v.get("end")
    if not (isinstance(start, str) and isinstance(end, str)):
        return None
    if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", start) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end)):
        return None
    return {"start": start, "end": end}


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
    if field in CONDITION_FIELDS:
        return {"field": field}
    if field in MED_FIELDS:
        out: dict[str, Any] = {"field": field}
        if field == "medication_washout":
            w = v.get("weeks")
            if isinstance(w, bool) or not isinstance(w, (int, float)):
                return None
            out["weeks"] = int(w)
        else:
            w = v.get("min_weeks", v.get("weeks"))
            if isinstance(w, bool) or not isinstance(w, (int, float)):
                return None
            out["min_weeks"] = int(w)
            out["must_cover_as_of"] = True
        return out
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
        return {"field": field, "op": op, "value": value, "unit": unit}
    # value / encounter_class：字符串比较
    if not isinstance(value, str) or not value.strip():
        return None
    return {"field": field, "op": "=", "value": value.strip()}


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



# ---------------------------------------------------------------------------
# 真实风格条款的确定性文本解析（仅当文本含“筛选”时启用；LLM 逻辑作为兜底）
# ---------------------------------------------------------------------------

_METRICS = {
    "SBP": {"terms": ["systolic blood pressure"], "cs": "LOINC", "unit": "mm[Hg]",
            "cat": "observation", "table": "observations", "field": "value_numeric"},
    "BMI": {"terms": ["body mass index", "BMI"], "cs": "LOINC", "unit": "kg/m2",
            "cat": "observation", "table": "observations", "field": "value_numeric"},
    "INS": {"terms": ["primary insurance"], "cs": "LOINC", "unit": None,
            "cat": "observation", "table": "observations", "field": "value"},
    "HTN": {"terms": ["essential hypertension", "hypertension"], "cs": "SNOMED-CT",
            "unit": None, "cat": "condition", "table": "conditions", "field": None},
    "MED": {"terms": [], "cs": "RxNorm", "unit": None,
            "cat": "medication", "table": "medications", "field": None},
}


def _norm_zh_unit(u: str) -> Optional[str]:
    t = str(u or "").lower()
    if "mmhg" in t or "mm[hg]" in t:
        return "mm[Hg]"
    if "kg/m" in t:
        return "kg/m2"
    if "%" in t:
        return "%"
    return None


def _rule_leaf(metric: str, pred: dict, tw: Optional[dict], label: str = "",
               terms_override=None, cs_override=None) -> dict:
    m = _METRICS.get(metric, {})
    return {
        "type": "leaf", "label": label or metric,
        "category": m.get("cat", "observation"),
        "table": m.get("table", "observations"),
        "search_terms": list(terms_override if terms_override is not None else m.get("terms", [])),
        "code_system": cs_override if cs_override is not None else m.get("cs"),
        "predicate": pred,
        "time_window": tw,
        "units": m.get("unit"),
        "aggregate": "all" if pred.get("field") in ("last_two_mean", "latest_vs_previous") else "latest",
        "numeric_only": metric in ("SBP", "BMI"),
    }


def _parse_numeric_comparators(clause: str, unit: Optional[str], field: str) -> list[dict]:
    """从子句抽取数值比较谓词（支持区间/达到/至少/低于/不高于/超过）。"""
    preds: list[dict] = []
    used = []

    def add(op, val):
        preds.append({"field": field, "op": op, "value": float(val), "unit": unit})

    # 区间：为 A 至 B（含两端） / A 至 B kg/m²
    for m in re.finditer(r"(?:为\s*)?(\d+(?:\.\d+)?)\s*至\s*(\d+(?:\.\d+)?)\s*(?:kg/m[²2]|mmHg|mm\[Hg\])?",
                         clause):
        if any(m.start() < e and m.end() > s for s, e in used):
            continue
        lo, hi = float(m.group(1)), float(m.group(2))
        # 仅当附近有单位或 clause 不是年龄（年龄已在前面处理）
        add(">=", lo)
        add("<=", hi)
        used.append((m.start(), m.end()))
    patterns = [
        (r"达到或超过\s*(\d+(?:\.\d+)?)", ">="),
        (r"不低于\s*(\d+(?:\.\d+)?)", ">="),
        (r"至少(?:为)?\s*(\d+(?:\.\d+)?)", ">="),
        (r"不高于\s*(\d+(?:\.\d+)?)", "<="),
        (r"低于\s*(\d+(?:\.\d+)?)", "<"),
        (r"低于\s*(\d+(?:\.\d+)?)", "<"),
        (r"超过\s*(\d+(?:\.\d+)?)", ">"),
        (r"达到\s*(\d+(?:\.\d+)?)", ">="),
    ]
    for pat, op in patterns:
        for m in re.finditer(pat, clause):
            if any(m.start() < e and m.end() > s for s, e in used):
                continue
            add(op, m.group(1))
            used.append((m.start(), m.end()))
    # 去掉可能由“至”区间重复抽取产生的重复谓词
    seen = set()
    out = []
    for pr in preds:
        key = (pr["op"], pr["value"])
        if key in seen:
            continue
        seen.add(key)
        out.append(pr)
    return out


def rule_logic_from_text(criterion: Criterion, as_of: str) -> Optional[dict]:
    """对真实风格条款做确定性解析；解析失败返回 None（再由 LLM logic 兜底）。"""
    text = criterion.text or ""
    if "筛选" not in text and not ("高血压诊断" in text or "原发性高血压诊断" in text):
        return None
    rel_tw = relative_window_from_text(text, as_of)

    # 1) 年龄（含上下界）
    if criterion.category == "demographic" or "年龄" in text:
        age_tree = age_logic_from_text(text)
        if age_tree is not None:
            return age_tree

    # 2) 药物（洗脱 / 稳定用药）
    if criterion.category == "medication" or any(d in text.lower() for d in ("lisinopril", "phentermine", "orlistat", "处方")):
        if any(d in text.lower() for d in ("lisinopril", "phentermine", "orlistat", "减重药", "处方")):
            terms = []
            for d in ("lisinopril", "phentermine", "orlistat"):
                if d in text.lower():
                    terms.append(d)
            if not terms:
                terms = ["lisinopril"] if "lisinopril" in text.lower() else []
            if terms:
                m = re.search(r"(\d+)\s*周", text)
                weeks = int(m.group(1)) if m else None
                if ("覆盖到筛选日" in text or "覆盖筛选日" in text) and weeks:
                    pred = {"field": "medication_stable", "min_weeks": weeks, "must_cover_as_of": True}
                elif any(k in text for k in ("洗脱", "停药", "停用", "仍使用", "曾新开具", "使用过")) and weeks:
                    pred = {"field": "medication_washout", "weeks": weeks}
                else:
                    pred = None
                if pred is not None:
                    return _rule_leaf("MED", pred, rel_tw, label=text[:60],
                                      terms_override=terms, cs_override="RxNorm")

    # 3) 就诊类型
    if criterion.category == "temporal" or "急诊" in text or "住院" in text:
        klass = None
        if "急诊" in text or "emergency" in text.lower():
            klass = "emergency"
        elif "住院" in text or "inpatient" in text.lower():
            klass = "inpatient"
        if klass:
            leaf = {"type": "leaf", "label": f"{klass} 就诊", "category": "temporal",
                    "table": "encounters", "search_terms": [], "code_system": None,
                    "predicate": {"field": "encounter_class", "op": "=", "value": klass},
                    "time_window": rel_tw, "units": None, "aggregate": "any",
                    "numeric_only": False}
            return leaf

    # 4) 诊断（活动 vs 既往/任何）
    if criterion.category == "condition" or "高血压诊断" in text or "原发性高血压诊断" in text:
        active = any(k in text for k in ("尚未结束", "尚未标记结束", "仍有效", "活动诊断", "筛选时仍"))
        # 注意 OBESITY INC-02 的“已记录的高血压诊断”属于 OR 分支，交由下方 OR 复合解析
        if "或者" not in text and "或者" not in text:
            return _rule_leaf("HTN", {"field": "condition_active" if active else "condition_any"},
                              None, label=text[:60])

    # 5) 保险文本
    if "主要保险" in text and "Medicare" in text:
        return _rule_leaf("INS", {"field": "value", "op": "=", "value": "Medicare"},
                          rel_tw, label="主要保险=Medicare")

    # 6) 肥胖复合 OR：BMI>=30 或 (27<=BMI<30 且 高血压诊断)
    if "或者" in text and "BMI" in text and "高血压" in text:
        m1 = re.search(r"BMI\s*达到\s*(\d+(?:\.\d+)?)", text)
        m2 = re.search(r"BMI\s*达到\s*(\d+(?:\.\d+)?)\s*但低于\s*(\d+(?:\.\d+)?)", text)
        if m1 and m2:
            a = float(m1.group(1))
            lo, hi = float(m2.group(1)), float(m2.group(2))
            t = _METRICS["BMI"]
            l1 = _rule_leaf("BMI", {"field": "value_numeric", "op": ">=", "value": a, "unit": t["unit"]},
                            rel_tw, f"BMI>={a:g}")
            l2 = _rule_leaf("BMI", {"field": "value_numeric", "op": ">=", "value": lo, "unit": t["unit"]},
                            rel_tw, f"BMI>={lo:g}")
            l3 = _rule_leaf("BMI", {"field": "value_numeric", "op": "<", "value": hi, "unit": t["unit"]},
                            rel_tw, f"BMI<{hi:g}")
            l4 = _rule_leaf("HTN", {"field": "condition_any"}, None, "高血压诊断")
            return {"op": "OR", "children": [l1, {"op": "AND", "children": [l2, l3, l4]}]}

    # 7) 数值观察（可能含多指标 AND / 区间 / 最近两次均值 / 任一次 / 趋势）
    if any(k in text for k in ("BMI", "收缩压")):
        metrics = []
        if "BMI" in text:
            metrics.append("BMI")
        if "收缩压" in text:
            metrics.append("SBP")
        if not metrics:
            return None
        field = "value_numeric"
        if "最近两次" in text and ("平均" in text or "均值" in text):
            field = "last_two_mean"
        elif "任一次" in text or "任一次有记录" in text:
            field = "value_numeric_any"
        leaves: list[dict] = []
        clauses = re.split(r"[，,；;]", text)
        for clause in clauses:
            if "筛选前" in clause or "期间" in clause:
                # 仍可能含比较（例如“筛选前 12 个月内最近一次 ... 至少 30”）
                pass
            cl_metrics = [mt for mt in metrics
                          if (mt == "BMI" and "BMI" in clause) or (mt == "SBP" and "收缩压" in clause)]
            if len(metrics) == 1:
                use_metrics = metrics
            else:
                use_metrics = cl_metrics
            if not use_metrics:
                continue
            if "较前一次未下降" in clause or "不低于前一次" in clause or "未下降" in clause:
                for mt in use_metrics:
                    if mt == "BMI":
                        u = _METRICS["BMI"]["unit"]
                        leaves.append(_rule_leaf("BMI", {"field": "latest_vs_previous", "op": ">=", "value": 0, "unit": u},
                                                 rel_tw, "最新BMI较前一次未下降"))
                continue
            # 仅处理含数字比较的子句（特别针对平均值之后无指标名的子句：用全局唯一指标）
            comps = _parse_numeric_comparators(clause, None, field)
            if not comps:
                continue
            for mt in use_metrics:
                u = _METRICS[mt]["unit"]
                for c in comps:
                    pr = dict(c)
                    pr["unit"] = u
                    if mt == "SBP" and field == "value_numeric_any" and pr["op"] not in (">=", ">"):
                        pass
                    leaves.append(_rule_leaf(mt, pr, rel_tw, f"{mt} {pr['op']} {pr['value']:g} {u}"))
        # 如果平均值子句没有指标名且被跳过，用全局唯一指标兜底（重新全局扫描比较词）
        if not leaves:
            return None
        if len(leaves) == 1:
            return leaves[0]
        # 对“最近两次”双边界/多指标均为 AND
        return {"op": "AND", "children": leaves}

    # 8) 未覆盖的真实风格条款 → 交 LLM
    return None


# ---------------------------------------------------------------------------
# 逻辑树规范化 / 补充
# ---------------------------------------------------------------------------

def _pred_category(pred: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    if not pred:
        return None, None
    f = pred.get("field")
    if f == "age":
        return "demographic", "patients"
    if f in CONDITION_FIELDS:
        return "condition", "conditions"
    if f in MED_FIELDS:
        return "medication", "medications"
    if f == "encounter_class":
        return "temporal", "encounters"
    return "observation", "observations"


def _norm_leaf(raw: dict, criterion: Criterion, fallback_terms=None,
               fallback_cs=None, fallback_tw=None, fallback_units=None) -> Optional[dict]:
    units = normalize_unit(raw.get("units")) if raw.get("units") else normalize_unit(fallback_units)
    pred = norm_predicate(raw.get("predicate"), fallback_unit=units)
    category = str(raw.get("category") or "").strip() or None
    if pred is not None:
        # 谓词决定所需表/类别，防止模型给错表（错表压力样例）
        pc, pt = _pred_category(pred)
        category = pc
        table = pt
    else:
        category = category or criterion.category
        table = _norm_table(raw.get("table"), CATEGORY_TABLE.get(category, "observations"))
    terms = raw.get("search_terms") or fallback_terms or []
    if isinstance(terms, str):
        terms = [terms]
    terms = [str(t).strip() for t in terms if str(t).strip()]
    cs = raw.get("code_system")
    if cs not in CODE_SYSTEMS:
        cs = fallback_cs
    if pred and pred.get("field") == "encounter_class":
        terms, cs = [], None
    tw = _norm_tw(raw.get("time_window")) or fallback_tw
    agg = raw.get("aggregate")
    if agg not in ("any", "latest", "all"):
        agg = "all" if pred and pred.get("field") in ("last_two_mean", "latest_vs_previous") else raw.get("aggregate")
    if agg not in ("any", "latest", "all"):
        agg = None
    return {
        "type": "leaf",
        "label": str(raw.get("label") or raw.get("text") or "").strip(),
        "category": category,
        "table": table,
        "search_terms": terms,
        "code_system": cs,
        "predicate": pred,
        "time_window": tw,
        "units": units,
        "aggregate": agg,
        "numeric_only": bool(raw.get("numeric_only", False)),
    }


def normalize_logic(raw: Any, criterion: Criterion, fallback: Optional[dict] = None) -> Optional[dict]:
    """把 LLM 给出的 logic 规范为树；缺失/非法时用 fallback（旧字段单叶）构造。"""
    if isinstance(raw, dict):
        op = str(raw.get("op") or "").upper()
        if op in ("AND", "OR") and isinstance(raw.get("children"), list):
            kids: list[dict] = []
            for child in raw["children"]:
                node = normalize_logic(child, criterion)
                if node is not None:
                    kids.append(node)
            if kids:
                if len(kids) == 1:
                    return kids[0]
                return {"op": op, "children": kids}
        leaf = _norm_leaf(raw, criterion)
        if leaf is not None and (leaf.get("predicate") is not None or leaf.get("category") in ("condition", "medication", "procedure")):
            return leaf
    if fallback is not None:
        leaf = _norm_leaf(fallback, criterion)
        return leaf
    return None


def enrich_logic(logic: Optional[dict], criterion: Criterion, as_of: str) -> Optional[dict]:
    """用确定性规则补充/校正逻辑树：相对时间窗、年龄区间、诊断活动状态、药物洗脱/稳定语义。"""
    if logic is None:
        return None
    text = criterion.text or ""
    rel_tw = relative_window_from_text(text, as_of)

    # 纯年龄条款：按文本正则重建（区间/上下限不丢）
    pure_age = logic.get("type") == "leaf" and (logic.get("predicate") or {}).get("field") == "age"
    pure_age = pure_age or criterion.category == "demographic"
    if pure_age:
        age_tree = age_logic_from_text(text)
        if age_tree is not None:
            logic = age_tree

    def walk(node: dict) -> None:
        if node.get("op") in ("AND", "OR"):
            for ch in node.get("children", []):
                walk(ch)
            return
        pred = node.get("predicate")
        category = node.get("category")
        # 相对时间窗：对观察/就诊/药物叶子统一按程序换算覆盖（药物叶子由语义参数控制筛窗）
        if rel_tw and category in ("observation", "temporal"):
            node["time_window"] = rel_tw
        if rel_tw and category == "medication":
            node["time_window"] = rel_tw
        if category == "condition":
            if not pred or pred.get("field") not in CONDITION_FIELDS:
                active = any(k in text for k in ("尚未结束", "尚未标记结束", "仍有效", "活动诊断", "仍在诊断", "current active"))
                node["predicate"] = {"field": "condition_active" if active else "condition_any"}
        if category == "medication":
            cur = (pred or {}).get("field")
            if cur not in MED_FIELDS:
                if any(k in text for k in ("洗脱", "停药", "停用", "仍使用", "曾新开具")):
                    m = re.search(r"(\d+)\s*周", text)
                    if m:
                        node["predicate"] = {"field": "medication_washout", "weeks": int(m.group(1))}
                elif "覆盖到筛选日" in text or "覆盖筛选日" in text:
                    m = re.search(r"(\d+)\s*周", text)
                    node["predicate"] = {"field": "medication_stable",
                                         "min_weeks": int(m.group(1)) if m else 4,
                                         "must_cover_as_of": True}
            elif cur == "medication_washout" and not pred.get("weeks"):
                m = re.search(r"(\d+)\s*周", text)
                if m:
                    node["predicate"] = {"field": "medication_washout", "weeks": int(m.group(1))}
        # 数值观察区间叶子常带 aggregate；规范 is_latest 用
        if node.get("predicate") and node["predicate"].get("field") in ("last_two_mean", "latest_vs_previous"):
            node["aggregate"] = "all"

    walk(logic)
    return logic


def logic_leaves(logic: Optional[dict]) -> list[dict]:
    """按树序返回全部叶节点（原地引用）。"""
    if not logic:
        return []
    if logic.get("op") in ("AND", "OR"):
        out: list[dict] = []
        for ch in logic.get("children", []):
            out.extend(logic_leaves(ch))
        return out
    return [logic]


def _assign_leaf_ids(logic: Optional[dict], cid: str) -> None:
    leaves = logic_leaves(logic)
    if len(leaves) == 1:
        leaves[0]["leaf_id"] = cid
        return
    for i, leaf in enumerate(leaves, 1):
        leaf["leaf_id"] = f"{cid}.L{i}"


def decompose_criterion(criterion: Criterion, protocol: dict, llm: LLMClient) -> Intent:
    """调用 LLM 拆解一条条款；返回 Intent（解析失败时重试一次）。"""
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": _prompt(criterion, protocol)},
    ]
    data: Any = None
    for _ in range(2):
        try:
            data = llm.chat_json(messages, temperature=0.0, max_tokens=1400)
            if isinstance(data, dict):
                break
        except (ValueError, KeyError):
            messages.append({"role": "user", "content": "只输出一个 JSON 对象，不要任何其他文字。"})
    if not isinstance(data, dict):
        data = {}

    as_of = str(protocol.get("as_of") or "2026-12-15")
    fallback_table = CATEGORY_TABLE.get(criterion.category, "observations")
    cs = data.get("code_system")
    if cs not in CODE_SYSTEMS:
        cs = None
    terms = data.get("search_terms") or []
    if isinstance(terms, str):
        terms = [terms]
    terms = [str(t).strip() for t in terms if str(t).strip()]
    if (criterion.predicate or {}).get("field") == "encounter_class":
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
    structured_field = (criterion.predicate or {}).get("field")
    if structured_field in ("last_two_mean", "latest_vs_previous"):
        agg = "all"
        if pred is None:
            pred = dict(criterion.predicate)
    if pred and pred.get("field") in ("last_two_mean", "latest_vs_previous"):
        agg = "all"
    tw = _norm_tw(data.get("time_window"))
    rel_tw = relative_window_from_text(criterion.text, as_of)
    if rel_tw is not None:
        tw = rel_tw

    fallback_leaf = {
        "type": "leaf", "label": criterion.text[:60],
        "category": criterion.category, "table": _norm_table(data.get("table"), fallback_table),
        "search_terms": terms, "code_system": cs, "time_window": tw,
        "predicate": pred, "units": units, "aggregate": agg,
        "numeric_only": bool(data.get("numeric_only")),
    }
    rule_tree = rule_logic_from_text(criterion, as_of)
    if rule_tree is not None:
        logic = normalize_logic(rule_tree, criterion, fallback=fallback_leaf)
    else:
        raw_logic = data.get("logic")
        if raw_logic is None and (str(data.get("op") or "").upper() in ("AND", "OR")
                                  or data.get("type") == "leaf"):
            # 模型偶尔直接返回裸逻辑树（未包在 logic 字段里）
            raw_logic = data
        logic = normalize_logic(raw_logic, criterion, fallback=fallback_leaf)
    logic = enrich_logic(logic, criterion, as_of)
    _assign_leaf_ids(logic, criterion.criterion_id)
    # 单一叶节点：保持旧版顶层字段（predicate/time_window/table/terms）一致
    leaves = logic_leaves(logic)
    if len(leaves) == 1 and logic is not None and logic.get("type") == "leaf":
        leaf = leaves[0]
        pred = leaf.get("predicate")
        terms = leaf.get("search_terms", terms)
        cs = leaf.get("code_system", cs)
        tw = leaf.get("time_window", tw)
        units = leaf.get("units", units)
        fallback_table = leaf.get("table", fallback_table)
        agg = leaf.get("aggregate", agg)

    return Intent(
        criterion_id=criterion.criterion_id,
        table=_norm_table(fallback_table, fallback_table),
        search_terms=terms,
        code_system=cs,
        time_window=tw,
        value_filter=vf,
        units=units,
        numeric_only=bool(data.get("numeric_only")),
        aggregate=agg,
        predicate=pred,
        logic=logic,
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
