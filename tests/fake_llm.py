"""测试用 FakeLLM：按提示词里的任务类型 + criterion_id 确定性作答。

仅用于离线验证闭环机制（不替代真实 LLM 行为）。
"""
from __future__ import annotations

import re
from typing import Any

SQL_INC01 = (
    "SELECT patient_id, birthdate, deathdate, "
    "CAST((julianday('2026-12-15') - julianday(birthdate))/365.25 AS INTEGER) AS age, "
    "CASE WHEN deathdate IS NULL OR deathdate > '2026-12-15' THEN 1 ELSE 0 END AS alive "
    "FROM patients WHERE patient_id = :patient_id"
)
SQL_OBS_TMPL = (
    "SELECT observation_id, date, code, description, value, value_numeric, units "
    "FROM observations WHERE patient_id = :patient_id AND code IN ('8480-6') "
    "AND units = 'mm[Hg]' AND value_numeric IS NOT NULL "
    "AND date BETWEEN '2025-12-15' AND '2026-12-15' "
    "ORDER BY date DESC, observation_id DESC"
)


class P0FakeLLM:
    model = "fake-p0"
    usage = {"prompt": 0, "completion": 0}
    calls = 0

    def chat_json(self, messages: list[dict], temperature: float = 0.0,
                  max_tokens: int = 800) -> Any:
        self.calls += 1
        text = "\n".join(m.get("content", "") for m in messages)
        kind = re.search(r"任务类型:\s*(\w+)", text)
        cid = re.search(r"criterion_id:\s*([A-Za-z0-9_\-]+)", text)
        task = kind.group(1) if kind else ""
        cid = cid.group(1) if cid else ""

        if task == "decompose":
            return self._decompose(cid)
        if task == "sql":
            sql = SQL_INC01 if cid == "INC-01" else (
                SQL_OBS_TMPL + (" LIMIT 1" if cid == "EXC-01" else "")
            )
            return {"sql": sql}
        if task == "adjudicate":
            return self._adjudicate(cid, text)
        raise AssertionError(f"unexpected prompt task: {task!r}")

    @staticmethod
    def _decompose(cid: str) -> dict:
        base = {
            "table": "observations",
            "search_terms": ["systolic blood pressure"],
            "code_system": "LOINC",
            "time_window": {"start": "2025-12-15", "end": "2026-12-15"},
            "value_filter": None,
            "units": "mm[Hg]",
            "numeric_only": True,
            "aggregate": "any",
        }
        if cid == "INC-01":
            return {
                "table": "patients", "search_terms": [], "code_system": None,
                "time_window": None,
                "value_filter": {"op": ">=", "value": 18, "unit": "year"},
                "units": None, "numeric_only": False, "aggregate": None,
            }
        if cid == "INC-02":
            return base
        if cid == "EXC-01":
            d = dict(base)
            d["value_filter"] = {"op": ">=", "value": 140, "unit": "mm[Hg]"}
            d["aggregate"] = "latest"
            return d
        raise AssertionError(f"unknown criterion {cid}")

    @staticmethod
    def _adjudicate(cid: str, text: str) -> dict:
        empty = "共 0 条" in text
        if empty:
            return {"status": "insufficient", "reason": "未检索到相关记录"}
        if cid in ("INC-01", "INC-02"):
            return {"status": "met", "reason": "证据满足条款"}
        if cid == "EXC-01":
            m = re.search(r'"value_numeric":\s*([0-9.]+)', text)
            val = float(m.group(1)) if m else 0.0
            if val >= 140:
                return {"status": "met", "reason": f"最新收缩压 {val} ≥ 140，命中排除"}
            return {"status": "not_met", "reason": f"最新收缩压 {val} < 140，未命中排除"}
        raise AssertionError(f"unknown criterion {cid}")
