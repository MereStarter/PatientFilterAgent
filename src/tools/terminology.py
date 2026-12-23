"""术语 → 编码 的确定性映射工具（terminology.search）。

对应 CONTRACT.md §3 的 ``terminology.search(term, code_system, limit)``。
无 LLM：同义词表精确命中优先，其次 description 大小写不敏感子串（前缀优先、描述更短者优先）。

同义词表来源：数据侧提供的 ``data/synonyms.csv``（或 JSON）；本模块的
``load_synonyms`` 读取 JSON 形式 ``{term: [{"code":..., "code_system":...}]}``。
"""
from __future__ import annotations

import json
from typing import Optional

from .db import Database

Code = tuple[str, str]  # (code, code_system)


def load_synonyms(path: str) -> dict[str, list[Code]]:
    """从 JSON 加载同义词表，键统一小写。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out: dict[str, list[Code]] = {}
    for term, entries in data.items():
        out[term.strip().lower()] = [
            (e["code"], e["code_system"]) for e in entries
        ]
    return out


class Terminology:
    def __init__(self, db: Optional[Database] = None, synonyms: Optional[dict[str, list[Code]]] = None,
                 *, rows: Optional[list] = None):
        if (db is None) == (rows is None):
            raise ValueError("Provide exactly one terminology source: db or rows")
        self._db = db
        if db is not None:
            rows = db.fetch_all("SELECT code, description, code_system FROM terminology")["rows"]
        self._rows: list[tuple[str, str, str]] = [
            (r[0], r[1], r[2]) for r in rows if r[0] is not None
        ]
        self._by_code: dict[Code, str] = {
            (c, cs): d for c, d, cs in self._rows
        }
        self._synonyms: dict[str, list[Code]] = {
            k.lower(): list(v) for k, v in (synonyms or {}).items()
        }

    def search(
        self, term: str, code_system: Optional[str] = None, limit: int = 20
    ) -> list[dict]:
        """返回 [{code, description, code_system}]，同义词命中优先。"""
        t = (term or "").strip().lower()
        if not t:
            return []
        seen: set[Code] = set()
        out: list[dict] = []

        def _emit(code: str, desc: str, cs: str) -> None:
            key = (code, cs)
            if key in seen:
                return
            if code_system is not None and cs != code_system:
                return
            seen.add(key)
            out.append({"code": code, "description": desc, "code_system": cs})

        # 0) 编码精确命中：协议正文可以直接指定 LOINC/SNOMED/RxNorm/CVX。
        for code, desc, cs in self._rows:
            if code.lower() == t:
                _emit(code, desc, cs)

        # 1) 同义词精确命中（高优先）
        for code, cs in self._synonyms.get(t, []):
            desc = self._by_code.get((code, cs))
            if desc is not None:
                _emit(code, desc, cs)

        # 2) description 子串（前缀优先，其次描述更短者优先）
        matches = [(c, d, cs) for c, d, cs in self._rows if t in (d or "").lower()]
        matches.sort(
            key=lambda r: (0 if (r[1] or "").lower().startswith(t) else 1, len(r[1] or ""))
        )
        for code, desc, cs in matches:
            _emit(code, desc, cs)

        return out[:limit]
