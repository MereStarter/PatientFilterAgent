"""确定性裁决器：对可结构化的数值/年龄/时间窗谓词用程序计算（带类型与单位检查）。

依据 `docs/AGENT_IMPROVEMENT_BRIEF.md` 优先级 P0：
- 模型只负责把条款解析为结构化 predicate / intent；**最终数值比较由本模块执行**；
- status、计算过程（reason）与引用行（evidence）保持一致；
- 不可解析、单位冲突、关键证据缺失 → 返回 insufficient 或 None（交 LLM），不猜。

支持的谓词（来自 protocol 的 `criterion.predicate`）：
  field == "age"                → 年龄（按条款文本中的截至日期），可选“存活”
  field == "value_numeric"      → 最新一条数值观察与阈值比较（单位检查）
  field == "last_two_mean"      → 时间窗内最近两次有效测量（date, observation_id 倒序）的均值与阈值比较
  field == "latest_vs_previous" → 最近一次与前一次的差与阈值比较
  field == "encounter_class"    → 是否出现某类就诊
  field == "value"              → 最新一条文本观察值与字符串比较
  无 predicate 且 category ∈ {condition, procedure} → 记录存在性（有证据=met；穷尽无证据=not_met）
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

from .state import Adjudication, Concept, Coverage, Criterion, Evidence, Intent
from .units import normalize_unit

_OPS = {
    ">=": lambda a, b: a >= b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    "<": lambda a, b: a < b,
    "=": lambda a, b: a == b,
}


def _cmp(value, op, threshold) -> bool:
    return _OPS[op](value, threshold)


def _as_float(x) -> Optional[float]:
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    return None


def _as_of(criterion: Criterion, intent: Intent) -> Optional[date]:
    """条款的参考日期：取 text 中出现的最晚 ISO 日期；否则取时间窗 end。"""
    dates = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", criterion.text)
    if dates:
        try:
            return date.fromisoformat(max(dates))
        except ValueError:
            pass
    tw = criterion.time_window or intent.time_window or {}
    if tw.get("end"):
        try:
            return date.fromisoformat(tw["end"][:10])
        except ValueError:
            return None
    return None


def _obs_id(e: Evidence) -> int:
    x = (e.extra or {}).get("observation_id")
    if isinstance(x, int):
        return x
    m = re.search(r"=(\d+)$", e.row_ref or "")
    return int(m.group(1)) if m else -1


def _in_window(value: Optional[str], tw: Optional[dict]) -> bool:
    if not tw:
        return True
    if not value:
        return False
    if tw.get("start") and value < tw["start"]:
        return False
    end = tw.get("end")
    if end:
        if len(end) == 10:
            if value[:10] > end:
                return False
        elif value > end:
            return False
    return True


def _valid_numeric_rows(criterion: Criterion, intent: Intent, concept: Concept,
                        evidence: list[Evidence]):
    """筛选可参与数值比较的有效行：数值型 + 单位一致 + 编码在落地集合内 + 在时间窗内。

    返回 (rows, invalid_count)；rows 按 (date, observation_id) 倒序。
    """
    pred = criterion.predicate or {}
    unit = normalize_unit(pred.get("unit") or intent.units)
    allowed = {c for c, _ in (concept.codes or [])}
    tw = criterion.time_window or intent.time_window
    rows = []
    invalid = 0
    for e in evidence:
        if e.table != "observations":
            continue
        v = _as_float(e.value_numeric)
        if v is None:
            invalid += 1
            continue
        if unit and normalize_unit(e.units) != unit:
            invalid += 1
            continue
        if allowed and e.code and e.code not in allowed:
            invalid += 1
            continue
        if not _in_window(e.date, tw):
            invalid += 1
            continue
        rows.append((e.date or "", _obs_id(e), v))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return rows, invalid


def _age(criterion: Criterion, intent: Intent, evidence: list[Evidence]) -> Optional[Adjudication]:
    pred = criterion.predicate or {}
    op, thr = pred.get("op"), pred.get("value")
    if op not in _OPS or not isinstance(thr, (int, float)):
        return None
    asof = _as_of(criterion, intent)
    if asof is None or not evidence:
        return None
    ex = evidence[0].extra or {}
    bd = ex.get("birthdate")
    if not bd:
        return None
    try:
        birth = date.fromisoformat(str(bd)[:10])
    except ValueError:
        return None
    age = asof.year - birth.year - ((asof.month, asof.day) < (birth.month, birth.day))
    ok = _cmp(age, op, thr)
    detail = f"截至 {asof.isoformat()} 年龄 {age} 岁（出生 {bd}），{op} {thr} → {'满足' if ok else '不满足'}"
    if "存活" in criterion.text:
        if "deathdate" not in ex:      # 无法确认是否存活 → 不猜，交 LLM
            return None
        dd = ex.get("deathdate")
        alive = (dd is None) or str(dd) > asof.isoformat()
        ok = ok and alive
        detail += f"；存活={alive}"
    return Adjudication(criterion.criterion_id, "met" if ok else "not_met", detail)


def _latest_numeric(criterion: Criterion, intent: Intent, concept: Concept,
                    evidence: list[Evidence], coverage: Coverage) -> Optional[Adjudication]:
    pred = criterion.predicate or {}
    op, thr = pred.get("op"), pred.get("value")
    if op not in _OPS or not isinstance(thr, (int, float)):
        return None
    rows, invalid = _valid_numeric_rows(criterion, intent, concept, evidence)
    unit = normalize_unit(pred.get("unit") or intent.units) or ""
    if not rows:
        if invalid:
            return Adjudication(criterion.criterion_id, "insufficient",
                                f"检索到 {invalid} 条观察，但单位/数值类型与条款要求不符（要求 {unit}），不能参与比较")
        if coverage.exhaustive:
            return Adjudication(criterion.criterion_id, "insufficient",
                                "时间窗内未检索到符合条件的数值记录，无法判断")
        return None
    d, oid, v = rows[0]
    ok = _cmp(v, op, thr)
    return Adjudication(
        criterion.criterion_id, "met" if ok else "not_met",
        f"最新数值 {v:g} {unit}（{d}，observation_id={oid}），{op} {thr} → {'满足' if ok else '不满足'}",
    )


def _two_measurement(criterion: Criterion, intent: Intent, concept: Concept,
                     evidence: list[Evidence], coverage: Coverage, mode: str) -> Optional[Adjudication]:
    pred = criterion.predicate or {}
    op = pred.get("op", ">=")
    thr = pred.get("value", 0)
    if op not in _OPS or not isinstance(thr, (int, float)):
        return None
    rows, invalid = _valid_numeric_rows(criterion, intent, concept, evidence)
    if len(rows) < 2:
        if len(rows) == 1:
            if coverage.exhaustive:
                return Adjudication(criterion.criterion_id, "not_met",
                                    "已检索完整时间窗，仅 1 条有效测量，不满足“至少两次”要求")
            return None
        if invalid:
            return Adjudication(criterion.criterion_id, "insufficient",
                                f"检索到 {invalid} 条观察，但单位/数值类型与条款要求不符，不能参与计算")
        if coverage.exhaustive:
            return Adjudication(criterion.criterion_id, "insufficient",
                                "时间窗内无有效数值记录，无法计算")
        return None
    d1, id1, v1 = rows[0]
    d2, id2, v2 = rows[1]
    if mode == "last_two_mean":
        calc = (v1 + v2) / 2.0
        detail = (f"最近两次 {v1:g}（{d1}，id={id1}）与 {v2:g}（{d2}，id={id2}），"
                  f"算术平均 {calc:g}")
    else:  # latest_vs_previous
        calc = v1 - v2
        detail = (f"最近一次 {v1:g}（{d1}，id={id1}）与前一次 {v2:g}（{d2}，id={id2}），"
                  f"差值 {calc:g}")
    ok = _cmp(calc, op, thr)
    return Adjudication(
        criterion.criterion_id, "met" if ok else "not_met",
        f"{detail}，{op} {thr} → {'满足' if ok else '不满足'}",
    )


def _encounter_class(criterion: Criterion, intent: Intent,
                     evidence: list[Evidence], coverage: Coverage) -> Optional[Adjudication]:
    want = (criterion.predicate or {}).get("value")
    if not isinstance(want, str):
        return None
    tw = criterion.time_window or intent.time_window
    hits = [e for e in evidence
            if (e.extra or {}).get("encounter_class") == want and _in_window(e.date, tw)]
    if hits:
        e = hits[0]
        return Adjudication(criterion.criterion_id, "met",
                            f"检索到 {len(hits)} 条 encounter_class={want} 就诊（如 {e.date}）")
    if coverage.exhaustive:
        return Adjudication(criterion.criterion_id, "not_met",
                            f"完整时间窗内未记录 encounter_class={want} 的就诊")
    return None


def _latest_text(criterion: Criterion, intent: Intent, evidence: list[Evidence],
                 coverage: Coverage) -> Optional[Adjudication]:
    pred = criterion.predicate or {}
    if pred.get("op") != "=" or not isinstance(pred.get("value"), str):
        return None
    want = pred["value"]
    tw = criterion.time_window or intent.time_window
    rows = [e for e in evidence if e.table == "observations" and _in_window(e.date, tw)]
    if not rows:
        if evidence:
            return Adjudication(criterion.criterion_id, "insufficient",
                                "检索到的记录不在时间窗内，无法判断")
        if coverage.exhaustive:
            return Adjudication(criterion.criterion_id, "insufficient",
                                "时间窗内未检索到该观察记录，无法判断")
        return None
    e = max(rows, key=lambda x: (x.date or "", _obs_id(x)))
    val = (e.extra or {}).get("value")
    if val is None:
        val = e.value
    ok = str(val).strip() == want.strip()
    return Adjudication(criterion.criterion_id, "met" if ok else "not_met",
                        f"最新记录值 {val!r}（{e.date}，id={_obs_id(e)}），期望 = {want!r} → {'满足' if ok else '不满足'}")


def _existence(criterion: Criterion, concept: Concept, evidence: list[Evidence],
               coverage: Coverage) -> Optional[Adjudication]:
    """condition/procedure 的记录存在性。"""
    if criterion.predicate:
        return None
    if criterion.category not in ("condition", "procedure"):
        return None
    if evidence:
        return Adjudication(criterion.criterion_id, "met",
                            f"检索到 {len(evidence)} 条相关记录（如 {evidence[0].date}）")
    if coverage.exhaustive:
        return Adjudication(criterion.criterion_id, "not_met",
                            "已检索完整编码集合，病历中未记录该诊断或操作")
    return None


def deterministic_adjudicate(criterion: Criterion, intent: Intent, concept: Concept,
                             evidence: list[Evidence],
                             coverage: Coverage) -> Optional[Adjudication]:
    """能确定性判定时返回 Adjudication；否则返回 None（交 LLM）。"""
    field = (criterion.predicate or {}).get("field")
    if field == "age":
        return _age(criterion, intent, evidence)
    if field == "value_numeric":
        return _latest_numeric(criterion, intent, concept, evidence, coverage)
    if field == "last_two_mean":
        return _two_measurement(criterion, intent, concept, evidence, coverage, "last_two_mean")
    if field == "latest_vs_previous":
        return _two_measurement(criterion, intent, concept, evidence, coverage, "latest_vs_previous")
    if field == "encounter_class":
        return _encounter_class(criterion, intent, evidence, coverage)
    if field == "value":
        return _latest_text(criterion, intent, evidence, coverage)
    if field is None:
        return _existence(criterion, concept, evidence, coverage)
    return None
