"""逻辑树叶节点的确定性裁决与逻辑树组合。

每个叶节点由 notes.py 检索/抽取得到 Evidence，并带自己的 coverage；
本模块只做确定性比较（不调用 LLM），支持：
- age / value_numeric / value_numeric_any / last_two_mean / latest_vs_previous /
  value / encounter_class
- condition_any / condition_active
- medication_washout / medication_stable
- predicate 为空的旧版 condition/procedure/medication 语义
AND/OR 组合采用保守三值逻辑：
- AND：任一 insufficient → insufficient；否则任一 not_met/expired → not_met；否则 met
- OR ：任一 met → met；否则任一 insufficient → insufficient；否则 not_met
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from .state import Adjudication, Coverage, Evidence
from .units import normalize_unit

_OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
        "<=": lambda a, b: a <= b, "<": lambda a, b: a < b, "=": lambda a, b: a == b}


def _in_window(value_date: Optional[str], tw: Optional[dict]) -> bool:
    if not tw:
        return True
    if not value_date:
        return False
    if tw.get("start") and value_date < tw["start"]:
        return False
    if tw.get("end") and value_date[:10] > tw["end"][:10]:
        return False
    return True


def _order(e: Evidence) -> int:
    x = (e.extra or {}).get("observation_id")
    if isinstance(x, int):
        return x
    try:
        return int((e.extra or {}).get("line", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _numeric_rows(evidence: list[Evidence], unit: Optional[str], tw: Optional[dict],
                  allowed_codes: Optional[set[str]] = None):
    rows = []
    invalid = 0
    for e in evidence:
        if e.table != "observations":
            continue
        v = e.value_numeric
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            invalid += 1
            continue
        if unit and normalize_unit(e.units) != normalize_unit(unit):
            invalid += 1
            continue
        if allowed_codes and e.code and e.code not in allowed_codes:
            invalid += 1
            continue
        if not _in_window(e.date, tw):
            invalid += 1
            continue
        rows.append((e.date or "", _order(e), float(v), e))
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return rows, invalid


def _two_distinct_dates(rows):
    """按日期从新到旧，每个日期取 latest 一条，返回前两个不同日期测量。"""
    picked, seen = [], set()
    for row in rows:
        day = row[0][:10]
        if day in seen:
            continue
        seen.add(day)
        picked.append(row)
        if len(picked) == 2:
            break
    return picked


def _cov_ok(coverage: Coverage) -> str:
    return "" if coverage.exhaustive else "；覆盖未穷尽"


def adjudicate_leaf(leaf, evidence: list[Evidence], coverage: Coverage,
                    as_of: str) -> Adjudication:
    """确定性裁决单个叶节点（leaf: loop.LeafPlan）。"""
    crit = leaf.criterion
    cid = crit.criterion_id
    pred = crit.predicate or {}
    field = pred.get("field")
    tw = crit.time_window or leaf.intent.time_window
    asof_date = date.fromisoformat(str(as_of)[:10])

    def insufficient(reason: str) -> Adjudication:
        return Adjudication(cid, "insufficient", reason + _cov_ok(coverage))

    if field == "age":
        op, thr = pred.get("op"), pred.get("value")
        if op not in _OPS or not isinstance(thr, (int, float)):
            return insufficient("年龄谓词不完整")
        bd = None
        for e in evidence:
            bd = (e.extra or {}).get("birthdate")
            if bd:
                break
        if not bd:
            return insufficient("文书中未找到出生日期")
        try:
            b = date.fromisoformat(str(bd)[:10])
        except ValueError:
            return insufficient("出生日期无法解析")
        age = asof_date.year - b.year - ((asof_date.month, asof_date.day) < (b.month, b.day))
        ok = _OPS[op](age, thr)
        return Adjudication(cid, "met" if ok else "not_met",
                            f"出生日期 {bd}，截至 {as_of} 年龄 {age} 岁，{op}{thr} → {'满足' if ok else '不满足'}")

    if field in ("value_numeric", "value_numeric_any", "last_two_mean", "latest_vs_previous"):
        op = pred.get("op")
        thr = pred.get("value")
        if op not in _OPS or not isinstance(thr, (int, float)):
            return insufficient("数值谓词不完整")
        unit = pred.get("unit") or leaf.intent.units
        allowed = {c for c, _ in leaf.concept.codes} if leaf.concept.codes else None
        rows, invalid = _numeric_rows(evidence, unit, tw, allowed)
        if not rows:
            if invalid:
                return insufficient(f"有 {invalid} 条观察但单位/类型与条款要求不符（要求 {unit}）")
            return insufficient("时间窗内无可用数值观察")
        if field == "value_numeric":
            d, _, v, e = rows[0]
            ok = _OPS[op](v, thr)
            return Adjudication(cid, "met" if ok else "not_met",
                                f"最新数值 {v:g} {unit}（{d}），{op} {thr} → {'满足' if ok else '不满足'}")
        if field == "value_numeric_any":
            hits = [r for r in rows if _OPS[op](r[2], thr)]
            if hits:
                d, _, v, _ = hits[0]
                return Adjudication(cid, "met", f"窗内存在 {v:g} {unit}（{d}），{op} {thr}")
            return Adjudication(cid, "not_met",
                                f"窗内 {len(rows)} 条数值均不满足 {op} {thr} {unit}（最新 {rows[0][2]:g}）")
        two = _two_distinct_dates(rows)
        if len(two) < 2:
            return Adjudication(cid, "not_met",
                                f"时间窗内只有 {len(two)} 个不同日期的有效测量，不满足“最近两次”要求")
        (d1, _, v1, _), (d2, _, v2, _) = two
        calc = (v1 + v2) / 2.0 if field == "last_two_mean" else (v1 - v2)
        detail = (f"最近两次不同日期 {v1:g}（{d1}）与 {v2:g}（{d2}），"
                  + ("均值" if field == "last_two_mean" else "差值") + f" {calc:g} {unit}")
        ok = _OPS[op](calc, thr)
        return Adjudication(cid, "met" if ok else "not_met",
                            detail + f"，{op} {thr} → {'满足' if ok else '不满足'}")

    if field == "value":
        if pred.get("op") != "=" or not isinstance(pred.get("value"), str):
            return insufficient("文本等值谓词不完整")
        want = pred["value"].strip()
        rows = [e for e in evidence if e.table == "observations" and _in_window(e.date, tw)]
        if not rows:
            return insufficient("时间窗内未检索到该文本观察记录")
        rows.sort(key=lambda e: (e.date or "", _order(e)), reverse=True)
        e = rows[0]
        val = (e.extra or {}).get("value")
        if val is None:
            val = e.value
        ok = str(val).strip() == want
        return Adjudication(cid, "met" if ok else "not_met",
                            f"最新记录值 {val!r}（{e.date}），期望 = {want!r} → {'满足' if ok else '不满足'}")

    if field == "encounter_class":
        want = pred.get("value")
        if not isinstance(want, str):
            return insufficient("encounter_class 缺少数值")
        hits = [e for e in evidence
                if e.table == "encounters"
                and (e.extra or {}).get("encounter_class") == want
                and _in_window(e.date, tw)]
        if hits:
            return Adjudication(cid, "met", f"时间窗内存在 {want} 就诊（{hits[0].date}）")
        return Adjudication(cid, "not_met", f"时间窗内未见 {want} 就诊记录")

    if field in ("condition_any", "condition_active"):
        conds = [e for e in evidence if e.table == "conditions"]
        if field == "condition_any":
            hits = []
            for e in conds:
                onset = (e.extra or {}).get("onset") or e.date
                if onset and str(onset)[:10] <= str(as_of)[:10]:
                    hits.append(e)
            if hits:
                return Adjudication(cid, "met", f"病历有诊断记录（{hits[0].extra.get('onset') or hits[0].date}）")
            return Adjudication(cid, "not_met", "病历中未见相关诊断记录")
        hits = []
        for e in conds:
            ex = e.extra or {}
            onset = str(ex.get("onset") or e.date or "")[:10]
            stop = ex.get("stop")
            if onset and onset <= str(as_of)[:10] and (stop is None or str(stop)[:10] >= str(as_of)[:10]):
                hits.append(e)
        if hits:
            return Adjudication(cid, "met", "筛选时存在未结束的诊断记录")
        return Adjudication(cid, "not_met", "筛选时未见仍有效（未结束）的相关诊断记录")

    if field in ("medication_washout", "medication_stable"):
        meds = [e for e in evidence if e.table == "medications"]
        recs = []
        for e in meds:
            ex = e.extra or {}
            start = str(ex.get("start") or e.date or "")[:10]
            stop = ex.get("stop")
            stop = str(stop)[:10] if stop else None
            if start and start <= str(as_of)[:10]:
                recs.append((start, stop, e))
        if field == "medication_washout":
            weeks = int(pred.get("weeks") or 0)
            if weeks <= 0:
                return insufficient("药物洗脱周数缺失")
            cutoff = (asof_date - timedelta(weeks=weeks)).isoformat()
            if any(stop is None or stop > cutoff for _, stop, _ in recs):
                return Adjudication(cid, "met", f"存在仍在使用或停药未满 {weeks} 周的处方（cutoff={cutoff}）")
            if recs:
                return Adjudication(cid, "expired", f"处方均已停用超过 {weeks} 周（cutoff={cutoff}），完成洗脱")
            return Adjudication(cid, "not_met", "病历中未见相关药物处方记录")
        min_weeks = int(pred.get("min_weeks") or pred.get("weeks") or 0)
        if min_weeks <= 0:
            return insufficient("稳定用药周数缺失")
        start_cut = (asof_date - timedelta(weeks=min_weeks)).isoformat()
        hit = any(start <= start_cut and (stop is None or stop >= str(as_of)[:10])
                  for start, stop, _ in recs)
        if hit:
            return Adjudication(cid, "met",
                                f"存在开始于 {start_cut} 或更早且覆盖筛选日的处方")
        return Adjudication(cid, "not_met", f"未见开始不晚于 {start_cut} 且覆盖筛选日的处方")

    if field is None and crit.category in ("condition", "procedure"):
        if evidence:
            return Adjudication(cid, "met", f"检索到 {len(evidence)} 条相关记录（如 {evidence[0].date}）")
        return Adjudication(cid, "not_met", "已检索全部已提供文书，未见相关诊断或操作记录")

    if field is None and crit.category == "medication":
        inw = [e for e in evidence if _in_window(e.date, tw)]
        if inw:
            return Adjudication(cid, "met", f"时间窗内检索到 {len(inw)} 条相关处方记录")
        before = [e for e in evidence if e.date and (tw or {}).get("start") and e.date < tw["start"]]
        if before:
            return Adjudication(cid, "expired", "仅找到时间窗之前的相关处方记录")
        return Adjudication(cid, "not_met", "已检索全部已提供文书，未记录时间窗内相关处方")

    return insufficient(f"不支持的子条件: field={field!r}")


def combine_logic(logic: Optional[dict], results: dict[str, Adjudication]) -> tuple[str, str]:
    """按逻辑树组合叶节点裁决（保守三值逻辑）；返回 (status, reason)。"""
    if logic is None:
        # 旧版单叶（无 logic）：若只有一个 leaf_id 直接返回
        if len(results) == 1:
            a = next(iter(results.values()))
            return a.status, a.reason
        return "insufficient", "缺少可执行逻辑树"

    def ev(node: dict) -> tuple[str, str]:
        op = node.get("op")
        if op in ("AND", "OR"):
            child = [ev(ch) for ch in node.get("children", [])]
            if not child:
                return "insufficient", "空逻辑组"
            if op == "AND":
                if any(st == "insufficient" for st, _ in child):
                    st = "insufficient"
                elif any(st in ("not_met", "expired") for st, _ in child):
                    st = "not_met"
                else:
                    st = "met"
            else:
                if any(st == "met" for st, _ in child):
                    st = "met"
                elif any(st == "insufficient" for st, _ in child):
                    st = "insufficient"
                else:
                    st = "not_met"
            reason = f"{op}(" + " ; ".join(f"{s}:{r}" for s, r in child) + ")"
            return st, reason
        lid = node.get("leaf_id")
        adj = results.get(lid)
        if adj is None:
            return "insufficient", f"缺少叶节点裁决 {lid}"
        return adj.status, adj.reason

    return ev(logic)
