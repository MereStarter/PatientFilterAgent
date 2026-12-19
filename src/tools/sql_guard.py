"""SQL 只读白名单校验 + LIMIT 强制。

安全模型（三层）：
1. 引擎层：连接用 sqlite `mode=ro` + `PRAGMA query_only=ON`（写操作在引擎层被拒，见 db.py）。
2. 语句层：只允许单条 SELECT 或 PRAGMA table_info（多语句、DDL/DML 直接拒绝，本模块）。
3. 结果层：强制 LIMIT、截断超长结果（本模块 + db.py）。

注意：不调用 `enable_load_extension`，因此 SQL 无法加载扩展。
"""
from __future__ import annotations

import re


class SqlGuardError(ValueError):
    """SQL 不满足只读/单语句约束。"""


DEFAULT_LIMIT = 50
MAX_ROWS = 200

_SELECT_RE = re.compile(r"^\s*SELECT\b", re.IGNORECASE)
_PRAGMA_TABLE_INFO_RE = re.compile(r"^\s*PRAGMA\s+table_info\s*\(", re.IGNORECASE)
# 检测语句末尾是否已有顶层 LIMIT n / LIMIT n,m / LIMIT n OFFSET m
_TAIL_LIMIT_RE = re.compile(
    r"\bLIMIT\s+\d+(?:\s*,\s*\d+)?(?:\s+OFFSET\s+\d+)?\s*;?\s*$",
    re.IGNORECASE,
)


def _single_statement(sql: str) -> str:
    s = (sql or "").strip()
    if not s:
        raise SqlGuardError("empty SQL")
    parts = [p.strip() for p in s.split(";")]
    nonempty = [p for p in parts if p]
    if len(nonempty) != 1:
        raise SqlGuardError("only a single statement is allowed")
    return nonempty[0]


def validate(sql: str) -> str:
    """校验并返回规范化后的单条只读语句；不满足抛 SqlGuardError。"""
    stmt = _single_statement(sql)
    if _PRAGMA_TABLE_INFO_RE.match(stmt):
        return stmt
    if not _SELECT_RE.match(stmt):
        raise SqlGuardError("only SELECT (or PRAGMA table_info) is allowed")
    return stmt


def is_select(stmt: str) -> bool:
    return _SELECT_RE.match((stmt or "").strip()) is not None


def ensure_limit(sql: str, default: int = DEFAULT_LIMIT) -> str:
    """若语句末尾没有 LIMIT，追加 ``LIMIT default``（PRAGMA 语句原样返回）。"""
    stmt = sql.strip()
    if not is_select(stmt):
        return stmt
    if _TAIL_LIMIT_RE.search(stmt):
        return stmt
    return f"{stmt} LIMIT {int(default)}"
