"""步骤② 概念落地表（ground）：由 LLM 给出的 search_terms → 术语工具确认编码。

确定性部分（不调 LLM）：terminology.search(term, code_system) 返回候选编码，
取前 max_per_term 个作为该条款「落地」的编码集合；覆盖账本据此检查是否已穷尽。
"""
from __future__ import annotations

from .llm import LLMClient
from .state import Concept, Intent
from ..tools.terminology import Terminology


def ground_intent(intent: Intent, terminology: Terminology, max_per_term: int = 5) -> Concept:
    """纯确定性：search_terms → codes（同义词优先 + 描述子串）。"""
    codes: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for term in intent.search_terms:
        for row in terminology.search(term, code_system=intent.code_system, limit=max_per_term):
            key = (row["code"], row["code_system"])
            if key not in seen:
                seen.add(key)
                codes.append(key)
    return Concept(
        criterion_id=intent.criterion_id,
        term="; ".join(intent.search_terms),
        codes=codes,
    )


def ground_protocol(intents: list[Intent], terminology: Terminology,
                    llm: LLMClient | None = None) -> list[Concept]:
    """对全部条款做术语落地。llm 参数保留（当前落地表查找是确定性的）。"""
    return [ground_intent(i, terminology) for i in intents]
