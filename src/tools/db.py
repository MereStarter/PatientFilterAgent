"""只读 SQLite 访问工具（db.query / db.schema）。

对应 CONTRACT.md §3 的 ``db.query`` / ``db.schema`` 签名。
安全：``mode=ro`` + ``query_only`` + 单语句 SELECT + 强制 LIMIT + 超时。
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from .sql_guard import validate, ensure_limit, DEFAULT_LIMIT, MAX_ROWS


class QueryTimeout(Exception):
    """查询超时。"""


class Database:
    """对单个 SQLite 文件的只读访问。"""

    def __init__(
        self,
        path: str,
        timeout_ms: int = 5000,
        max_rows: int = MAX_ROWS,
        default_limit: int = DEFAULT_LIMIT,
    ):
        if not os.path.exists(path):
            raise FileNotFoundError(f"database not found: {path}")
        self.path = os.path.abspath(path)
        self.timeout_ms = timeout_ms
        self.max_rows = max_rows
        self.default_limit = default_limit

    # ---- internal ----
    def _connect(self) -> sqlite3.Connection:
        # mode=ro：文件层只读；uri=True 允许 file:...?mode=ro
        conn = sqlite3.connect(f"{Path(self.path).as_uri()}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON;")
        # 超时：progress handler 每 1000 条 VM 指令检查一次耗时
        deadline = time.monotonic() + self.timeout_ms / 1000.0

        def _progress() -> int:
            if time.monotonic() > deadline:
                raise QueryTimeout(f"query exceeded {self.timeout_ms}ms")
            return 0

        conn.set_progress_handler(_progress, 1000)
        return conn

    def _run(
        self, sql: str, row_cap: Optional[int], apply_limit: bool = True,
        params: Optional[dict | tuple] = None,
    ) -> dict[str, Any]:
        stmt = validate(sql)
        if apply_limit:
            stmt = ensure_limit(stmt, self.default_limit)
        conn = self._connect()
        try:
            if params is not None:
                cur = conn.execute(stmt, params)
            else:
                cur = conn.execute(stmt)
            columns = [d[0] for d in cur.description] if cur.description else []
            if row_cap is None:
                rows = cur.fetchall()
                truncated = False
            else:
                rows = cur.fetchmany(row_cap + 1)
                truncated = len(rows) > row_cap
                rows = rows[:row_cap]
            return {
                "columns": columns,
                "rows": [list(r) for r in rows],
                "row_count": len(rows),
                "truncated": truncated,
            }
        finally:
            conn.close()

    # ---- public (CONTRACT) ----
    def query(self, sql: str, params: Optional[dict | tuple] = None) -> dict[str, Any]:
        """db.query(sql[, params])：只读查询，强制 LIMIT，结果截断到 max_rows。

        params 为可选命名参数（SQL 中用 :name 占位）。
        """
        return self._run(sql, self.max_rows, apply_limit=True, params=params)

    def fetch_all(self, sql: str, params: Optional[dict | tuple] = None) -> dict[str, Any]:
        """内部用：带守卫但不截断、不加默认 LIMIT（术语表/配置加载）。不进 CONTRACT 工具面。"""
        return self._run(sql, None, apply_limit=False, params=params)

    def schema(self) -> dict[str, Any]:
        """db.schema()：返回所有表及其列。"""
        conn = self._connect()
        try:
            tables = []
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ):
                cols = [
                    {"name": r[1], "type": r[2]}
                    for r in conn.execute(f'PRAGMA table_info("{name}")')
                ]
                tables.append({"name": name, "columns": cols})
            return {"tables": tables}
        finally:
            conn.close()
