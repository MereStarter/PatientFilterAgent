"""工具层：术语映射 + 只读 SQL（全部确定性、无 LLM）。"""
from .db import Database, QueryTimeout
from .sql_guard import SqlGuardError, validate, ensure_limit, DEFAULT_LIMIT, MAX_ROWS
from .terminology import Terminology, load_synonyms

__all__ = [
    "Database", "QueryTimeout",
    "SqlGuardError", "validate", "ensure_limit", "DEFAULT_LIMIT", "MAX_ROWS",
    "Terminology", "load_synonyms",
]
