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
    time_window: Optional[dict] = None   # 协议里可选的结构化提示（仅作 prompt 参考）
    predicate: Optional[dict] = None


@dataclass
class Intent:          # 拆条产物：一条条款的检索意图（decompose 步）
    criterion_id: str
    table: str
    search_terms: list[str] = field(default_factory=list)
    code_system: Optional[str] = None
    time_window: Optional[dict] = None
    value_filter: Optional[dict] = None
    units: Optional[str] = None
    numeric_only: bool = False
    aggregate: Optional[str] = None   # any | latest | all | null
    predicate: Optional[dict] = None  # 拆条得到的结构化判定谓词（仅当条款未提供时使用）
    logic: Optional[dict] = None      # 可执行逻辑树（叶节点/AND/OR）；复合条款使用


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
    extra: Optional[dict] = None

    def to_output(self) -> dict[str, Any]:
        """CONTRACT §4 evidence[] 的单条（去掉 criterion_id）。"""
        d = asdict(self)
        d.pop("criterion_id", None)
        return d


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
    search_scope: Optional[dict] = None   # 文本模式：实际搜索范围/时间窗/截断/补查记录

    def to_output(self) -> dict[str, Any]:
        """CONTRACT §4 coverage block（codes_searched 为代码字符串列表）。"""
        out = {
            "codes_searched": sorted({c for c, _ in self.codes_searched}),
            "tables_queried": sorted(self.tables_queried),
            "exhaustive": self.exhaustive,
            "gap_note": self.gap_note,
        }
        if self.search_scope is not None:
            out["search_scope"] = self.search_scope
        return out


@dataclass
class State:
    criteria: list[Criterion] = field(default_factory=list)
    intents: list[Intent] = field(default_factory=list)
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
            "intents": [asdict(i) for i in self.intents],
            "concepts": [asdict(c) for c in self.concepts],
            "evidence": {k: [e.to_output() for e in v] for k, v in self.evidence.items()},
            "adjudications": [asdict(a) for a in self.adjudications],
            "coverage": {k: v.to_output() for k, v in self.coverage.items()},
            "decision": self.decision,
            "missing_docs": self.missing_docs,
        }
