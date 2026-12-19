"""三张清单（裁决表 / 证据表 / 覆盖账本）的数据结构 + 序列化。

对应 AGENT_PLAN §4 与 CONTRACT.md §4 的输出字段。这是状态的核心资产：
结构化、可序列化、可审计——「漏条在结构上不可能」依赖这些清单被覆盖门逐条检查。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Literal, Optional

CriterionStatus = Literal["met", "not_met", "expired", "insufficient"]
Decision = Literal["eligible", "ineligible", "pending_review"]


@dataclass
class Criterion:
    criterion_id: str
    kind: str          # "inclusion" | "exclusion"
    category: str      # demographic|condition|medication|observation|procedure|temporal
    text: str


@dataclass
class Concept:         # 概念落地表一行
    criterion_id: str
    term: str
    codes: list[tuple[str, str]]   # [(code, code_system)]


@dataclass
class Evidence:        # 证据表一行
    criterion_id: str
    table: str
    description: str
    query: str
    row_ref: str
    code: Optional[str] = None
    code_system: Optional[str] = None
    value: Optional[str] = None
    value_numeric: Optional[float] = None
    units: Optional[str] = None
    date: Optional[str] = None


@dataclass
class Adjudication:    # 裁决表一行
    criterion_id: str
    status: CriterionStatus
    reason: str


@dataclass
class Coverage:        # 覆盖账本一行
    criterion_id: str
    exhaustive: bool
    codes_searched: set[tuple[str, str]] = field(default_factory=set)
    tables_queried: set[str] = field(default_factory=set)
    gap_note: str = ""


@dataclass
class State:
    criteria: list[Criterion] = field(default_factory=list)
    concepts: list[Concept] = field(default_factory=list)
    evidence: dict[str, list[Evidence]] = field(default_factory=dict)      # criterion_id -> rows
    adjudications: list[Adjudication] = field(default_factory=list)
    coverage: dict[str, Coverage] = field(default_factory=dict)            # criterion_id -> ledger
    decision: Optional[Decision] = None
    missing_docs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 友好结构（set → 有序 list）。"""
        return {
            "criteria": [asdict(c) for c in self.criteria],
            "concepts": [asdict(c) for c in self.concepts],
            "evidence": {k: [asdict(e) for e in v] for k, v in self.evidence.items()},
            "adjudications": [asdict(a) for a in self.adjudications],
            "coverage": {
                k: {
                    "criterion_id": v.criterion_id,
                    "exhaustive": v.exhaustive,
                    "codes_searched": sorted([list(x) for x in v.codes_searched]),
                    "tables_queried": sorted(v.tables_queried),
                    "gap_note": v.gap_note,
                }
                for k, v in self.coverage.items()
            },
            "decision": self.decision,
            "missing_docs": self.missing_docs,
        }
