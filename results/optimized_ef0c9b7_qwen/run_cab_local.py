"""Run the CAB tool benchmark with local SQL results and safe retry diagnostics."""
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts import run_cab_p2
from src.tools.db import Database


class LocalCabDatabase(Database):
    def query(self, sql, params=None):
        try:
            return super().query(sql, params)
        except sqlite3.DatabaseError as exc:
            # SQLite can include row values in runtime errors. The model gets
            # only a fixed diagnostic category when the runner requests a retry.
            category = next((label for prefix, label in (
                ("no such column", "unknown column"),
                ("no such table", "unknown table"),
                ("ambiguous column name", "ambiguous column"),
                ("no such function", "unknown function"),
                ("near ", "SQL syntax error"),
                ("interrupted", "query interrupted"),
            ) if str(exc).lower().startswith(prefix)), "SQLite execution error")
            print(f"[local SQL diagnostic] {category}", flush=True)
            raise RuntimeError(category) from None


if __name__ == "__main__":
    run_cab_p2.Database = LocalCabDatabase
    raise SystemExit(run_cab_p2.main())
