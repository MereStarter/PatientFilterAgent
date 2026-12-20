"""S 臂：固定 SQL 基线（确定性、无 LLM、不进 agent 循环）。

每个协议一份手写 SQL + 三态规则（同一可见病历库）。
P0 目前只有 PROTO-BP-001；新协议在 FIXED_HANDLERS 里按同样模板增加。
"""
from __future__ import annotations

from datetime import date
from typing import Any, Callable

from ..tools.db import Database

AS_OF = "2026-12-15"
WINDOW_START = "2025-12-15"


def _ev(table: str, query: str, row_ref: str, **kw: Any) -> dict:
    ev: dict[str, Any] = {
        "table": table, "description": "", "query": query, "row_ref": row_ref,
        "code": None, "code_system": None, "value": None, "value_numeric": None,
        "units": None, "date": None, "extra": None,
    }
    ev.update(kw)
    return ev


def _cov(codes: tuple = (), tables: tuple = ()) -> dict:
    return {"codes_searched": list(codes), "tables_queried": list(tables),
            "exhaustive": True, "gap_note": ""}


def run_proto_bp_001(patient_id: str, db: Database) -> dict[str, Any]:
    criteria: list[dict] = []

    # INC-01：截至 2026-12-15 年龄 >= 18 且仍存活
    q1 = "SELECT patient_id, birthdate, deathdate FROM patients WHERE patient_id = :patient_id"
    rows = db.query(q1, params={"patient_id": patient_id})["rows"]
    if not rows:
        st1, reason1, ev1 = "insufficient", "患者表中无该患者记录", []
    else:
        pid, bd, dd = rows[0]
        ref, birth = date.fromisoformat(AS_OF), date.fromisoformat(bd)
        age = ref.year - birth.year - ((ref.month, ref.day) < (birth.month, birth.day))
        alive = dd is None or dd > AS_OF
        st1 = "met" if (age >= 18 and alive) else "not_met"
        reason1 = f"出生 {bd}，{AS_OF} 时 {age} 岁，存活={alive}"
        ev1 = [_ev("patients", q1, f"patients.patient_id={pid}",
                   extra={"birthdate": bd, "deathdate": dd, "age": age, "alive": int(alive)})]
    criteria.append({"criterion_id": "INC-01", "status": st1, "reason": reason1,
                     "evidence": ev1, "coverage": _cov(tables=("patients",))})

    # INC-02：时间窗内至少一条数值型收缩压（LOINC 8480-6，mm[Hg]）
    q2 = ("SELECT observation_id, date, code, description, value, value_numeric, units "
          "FROM observations WHERE patient_id = :patient_id AND code IN ('8480-6') "
          "AND units = 'mm[Hg]' AND value_numeric IS NOT NULL "
          f"AND date BETWEEN '{WINDOW_START}' AND '{AS_OF}' "
          "ORDER BY date DESC, observation_id DESC")
    rows2 = db.query(q2, params={"patient_id": patient_id})["rows"]
    ev2 = [_ev("observations", q2, f"observations.observation_id={r[0]}",
               code=r[2], code_system="LOINC", description=r[3] or "",
               value=str(r[4]), value_numeric=r[5], units=r[6], date=r[1],
               extra={"observation_id": r[0], "date": r[1], "code": r[2],
                      "value_numeric": r[5], "units": r[6]})
           for r in rows2]
    st2 = "met" if rows2 else "insufficient"
    reason2 = f"时间窗内收缩压记录 {len(rows2)} 条" if rows2 else "时间窗内无 8480-6 收缩压记录"
    criteria.append({"criterion_id": "INC-02", "status": st2, "reason": reason2,
                     "evidence": ev2, "coverage": _cov(("8480-6",), ("observations",))})

    # EXC-01：时间窗内最新一条收缩压 >= 140（最新 = date 最大；同日 observation_id 最大）
    q3 = q2 + " LIMIT 1"
    rows3 = db.query(q3, params={"patient_id": patient_id})["rows"]
    if not rows3:
        st3, reason3, ev3 = "insufficient", "无时间窗内收缩压记录，无法判断是否命中排除", []
    else:
        r = rows3[0]
        val = r[5]
        st3 = "met" if (val is not None and val >= 140) else "not_met"
        reason3 = f"最新收缩压 {val} mm[Hg]（{r[1]}）" + ("≥140，命中排除" if st3 == "met" else "<140，未命中")
        ev3 = [_ev("observations", q3, f"observations.observation_id={r[0]}",
                   code=r[2], code_system="LOINC", description=r[3] or "",
                   value=str(r[4]), value_numeric=r[5], units=r[6], date=r[1],
                   extra={"observation_id": r[0], "date": r[1], "code": r[2],
                          "value_numeric": r[5], "units": r[6]})]
    criteria.append({"criterion_id": "EXC-01", "status": st3, "reason": reason3,
                     "evidence": ev3, "coverage": _cov(("8480-6",), ("observations",))})

    # 患者级三态（与 CONTRACT §4 相同规则）
    st = {c["criterion_id"]: c["status"] for c in criteria}
    if any(s == "insufficient" for s in st.values()):
        decision = "pending_review"
    elif st.get("EXC-01") == "met" or st.get("INC-01") in ("not_met", "expired") \
            or st.get("INC-02") in ("not_met", "expired"):
        decision = "ineligible"
    else:
        decision = "eligible"

    missing: list[str] = []
    if st2 == "insufficient":
        missing.append("需补件以判定 INC-02：2025-12-15 至 2026-12-15 至少一条数值型收缩压记录（LOINC 8480-6）")
    if st3 == "insufficient":
        missing.append("需补件以判定 EXC-01：时间窗内最新一条数值型收缩压记录")

    return {
        "patient_id": patient_id,
        "protocol_id": "PROTO-BP-001",
        "arm": "S",
        "model": "fixed-sql",
        "decision": decision,
        "criteria": criteria,
        "missing_docs": missing,
        "trace": {"steps": [{"step": 0, "name": "fixed_sql", "summary": "手写固定 SQL 基线（无 LLM）"}],
                  "token_usage": {"prompt": 0, "completion": 0}},
    }


FIXED_HANDLERS: dict[str, Callable[[str, Database], dict[str, Any]]] = {
    "PROTO-BP-001": run_proto_bp_001,
}
