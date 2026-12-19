"""步骤⑥ 覆盖自检（coverage gate）：**纯规则、零 LLM、确定性**。

这是 H2 主张的机制核心：
- 覆盖账本记录「已查编码 × 已查表」；
- 硬约束：status ∈ {not_met, expired, insufficient} ⟹ coverage.exhaustive == true；
- 未穷尽且给出了这类结论 → 覆盖门拒绝 → 触发回退（补术语/补查）。
"""
from __future__ import annotations

from typing import Optional

from .state import Adjudication, Concept, Coverage, Criterion, Decision, Intent

CATEGORY_TABLE = {
    "demographic": "patients",
    "condition": "conditions",
    "medication": "medications",
    "observation": "observations",
    "procedure": "procedures",
    "temporal": "encounters",
}

# 这些 status 需要「已穷尽」才允许输出
NEEDS_EXHAUSTIVE = ("not_met", "expired", "insufficient")


def required_tables(criterion: Criterion, intent: Optional[Intent] = None) -> set[str]:
    tables = {CATEGORY_TABLE.get(criterion.category, "observations")}
    if intent is not None and intent.table:
        tables.add(intent.table)
    return tables


def build_coverage(criterion: Criterion, intent: Intent, concept: Concept,
                   tables_queried: set[str], codes_searched: set[tuple[str, str]]) -> Coverage:
    need_codes = set(concept.codes)
    need_tables = required_tables(criterion, intent)
    missing_codes = need_codes - set(codes_searched)
    missing_tables = need_tables - set(tables_queried)
    exhaustive = not missing_codes and not missing_tables
    gap = ""
    if not exhaustive:
        parts = []
        if missing_codes:
            parts.append("未查编码: " + ",".join(sorted(c for c, _ in missing_codes)))
        if missing_tables:
            parts.append("未查表: " + ",".join(sorted(missing_tables)))
        gap = "；".join(parts)
    return Coverage(
        criterion_id=criterion.criterion_id,
        exhaustive=exhaustive,
        codes_searched=set(codes_searched),
        tables_queried=set(tables_queried),
        gap_note=gap,
    )


def gate_ok(status: str, coverage: Coverage) -> bool:
    """覆盖门规则：给定 status，当前覆盖账本是否允许该结论输出。"""
    if status in NEEDS_EXHAUSTIVE:
        return bool(coverage.exhaustive)
    return True


def compute_decision(criteria: list[Criterion], adjudications: list[Adjudication]) -> Decision:
    """患者级 decision 规则（CONTRACT §4）：pending_review → ineligible → eligible。"""
    by_id = {a.criterion_id: a for a in adjudications}
    if any(a.status == "insufficient" for a in adjudications):
        return "pending_review"
    for c in criteria:
        a = by_id.get(c.criterion_id)
        if a is None:
            return "pending_review"
        if c.kind == "exclusion" and a.status == "met":
            return "ineligible"
        if c.kind == "inclusion" and a.status in ("not_met", "expired"):
            return "ineligible"
    return "eligible"


def missing_docs(criteria: list[Criterion], adjudications: list[Adjudication]) -> list[str]:
    by_id = {a.criterion_id: a for a in adjudications}
    out: list[str] = []
    for c in criteria:
        a = by_id.get(c.criterion_id)
        if a is not None and a.status == "insufficient":
            out.append(f"需补件以判定 {c.criterion_id}：{c.text}")
    return out
