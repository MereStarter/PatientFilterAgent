"""Independent fixed-SQL P1 baseline. Reads visible EHR and protocol, never truth.

Usage: python scripts/run_p1_fixed_sql.py --db data/p1/ehr.sqlite \
  --cohort data/p1/cohort.json --protocols-dir protocols --out results/p1_S.jsonl
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date
from pathlib import Path

AS_OF = "2026-12-15"
START = "2023-12-15"
PROTOCOLS = (
    "PROTO-TRIAL-HEALTHY-001",
    "PROTO-TRIAL-OBESITY-001",
    "PROTO-TRIAL-HTN-001",
    "PROTO-MEDICARE-IBT-001",
)
BP = "8480-6"
BMI = "39156-5"
INSURANCE = "76437-3"
HYPERTENSION = "59621000"


def years(birthdate: str) -> int:
    b = date.fromisoformat(birthdate)
    d = date.fromisoformat(AS_OF)
    return d.year - b.year - ((d.month, d.day) < (b.month, b.day))


def evidence(table: str, query: str, row: sqlite3.Row, primary_key: str) -> dict:
    return {
        "table": table,
        "row_ref": f"{table}.{primary_key}={row[primary_key]}",
        "query": query,
        "code": row["code"] if "code" in row.keys() else None,
        "code_system": {"observations": "LOINC", "conditions": "SNOMED-CT", "medications": "RxNorm"}.get(table),
        "description": row["description"] if "description" in row.keys() else "",
        "value": row["value"] if "value" in row.keys() else None,
        "value_numeric": row["value_numeric"] if "value_numeric" in row.keys() else None,
        "units": row["units"] if "units" in row.keys() else None,
        "date": row["date"] if "date" in row.keys() else row["start"] if "start" in row.keys() else None,
        "extra": {k: row[k] for k in row.keys()},
    }


def read_one(conn: sqlite3.Connection, query: str, params: tuple, table: str, key: str):
    row = conn.execute(query, params).fetchone()
    return row, [evidence(table, query, row, key)] if row else []


def patient_packet(conn: sqlite3.Connection, patient_id: str, med_codes: tuple[str, ...]) -> dict:
    q = "SELECT patient_id,birthdate,deathdate FROM patients WHERE patient_id=?"
    patient, patient_ev = read_one(conn, q, (patient_id,), "patients", "patient_id")
    if patient is None:
        raise ValueError(f"Patient missing from visible DB: {patient_id}")
    observations = {}
    for code, unit, numeric in ((BP, "mm[Hg]", True), (BMI, "kg/m2", True), (INSURANCE, None, False)):
        q = ("SELECT observation_id,date,code,description,value,value_numeric,units,value_type "
             "FROM observations WHERE patient_id=? AND code=? AND date BETWEEN ? AND ? ")
        args: list = [patient_id, code, START, AS_OF]
        if unit:
            q += "AND units=? "
            args.append(unit)
        q += "AND value_numeric IS NOT NULL " if numeric else "AND value_type='text' "
        q += "ORDER BY date DESC,observation_id DESC LIMIT 1"
        observations[code] = read_one(conn, q, tuple(args), "observations", "observation_id")
    q = ("SELECT condition_id,start,code,description FROM conditions "
         "WHERE patient_id=? AND code=? AND start<=? ORDER BY start DESC,condition_id DESC LIMIT 1")
    condition = read_one(conn, q, (patient_id, HYPERTENSION, AS_OF), "conditions", "condition_id")
    marks = ",".join("?" for _ in med_codes)
    q = ("SELECT medication_id,start,code,description FROM medications "
         f"WHERE patient_id=? AND code IN ({marks}) AND start BETWEEN ? AND ? "
         "ORDER BY start DESC,medication_id DESC LIMIT 1")
    med_recent = read_one(conn, q, (patient_id, *med_codes, "2024-01-01", AS_OF), "medications", "medication_id")
    q = ("SELECT medication_id,start,code,description FROM medications "
         f"WHERE patient_id=? AND code IN ({marks}) AND start<? "
         "ORDER BY start DESC,medication_id DESC LIMIT 1")
    med_old = read_one(conn, q, (patient_id, *med_codes, "2024-01-01"), "medications", "medication_id")
    return {"patient": (patient, patient_ev), "observations": observations,
            "hypertension": condition, "med_recent": med_recent, "med_old": med_old}


def classify(pid: str, cid: str, packet: dict) -> tuple[str, list[dict], str, tuple[str, ...], tuple[str, ...]]:
    patient, pe = packet["patient"]
    age = years(patient["birthdate"])
    if cid == "INC-01":
        return ("met" if age >= 18 else "not_met", pe, f"服务参考日年龄 {age} 岁", (), ("patients",))
    if cid == "EXC-02":
        limit = 75 if pid == "PROTO-TRIAL-HEALTHY-001" else 70
        return ("met" if age > limit else "not_met", pe, f"年龄 {age} 岁；排除阈值 >{limit}", (), ("patients",))
    if (pid, cid) in (("PROTO-TRIAL-HEALTHY-001", "EXC-01"), ("PROTO-TRIAL-HTN-001", "INC-02")):
        row, ev = packet["hypertension"]
        return ("met" if row else "not_met", ev, "已查原发性高血压诊断", (HYPERTENSION,), ("conditions",))
    if pid == "PROTO-TRIAL-HTN-001" and cid == "INC-03":
        row, ev = packet["med_recent"]
        old, old_ev = packet["med_old"]
        st = "met" if row else "expired" if old else "not_met"
        return (st, ev if row else old_ev, "已查 lisinopril 处方及时间窗", packet["med_codes"], ("medications",))
    if pid == "PROTO-MEDICARE-IBT-001" and cid == "INC-02":
        row, ev = packet["observations"][INSURANCE]
        st = "insufficient" if row is None else "met" if row["value"] == "Medicare" else "not_met"
        return (st, ev, "最新主要保险调查；仅为自报", (INSURANCE,), ("observations",))
    code = BMI if ((pid == "PROTO-TRIAL-HEALTHY-001" and cid in ("INC-04", "INC-05"))
                   or (pid, cid) in (("PROTO-TRIAL-OBESITY-001", "INC-02"), ("PROTO-MEDICARE-IBT-001", "INC-03"))) else BP
    row, ev = packet["observations"][code]
    if row is None:
        return ("insufficient", [], "时间窗内未找到所需数值观察", (code,), ("observations",))
    value = row["value_numeric"]
    if pid == "PROTO-TRIAL-HEALTHY-001":
        valid = value >= 90 if cid == "INC-02" else value <= 140 if cid == "INC-03" else value >= 18 if cid == "INC-04" else value <= 35
    elif pid == "PROTO-TRIAL-OBESITY-001":
        valid = value >= 30 if cid == "INC-02" else value >= 160
    elif pid == "PROTO-TRIAL-HTN-001":
        valid = value >= 130 if cid == "INC-04" else value >= 180
    else:
        valid = value >= 30
    return ("met" if valid else "not_met", ev, f"最新 {code} 数值 {value}，日期 {row['date']}", (code,), ("observations",))


def run(db: Path, cohort_path: Path, protocols_dir: Path, out: Path, split: str = "all") -> dict:
    if out.exists():
        raise FileExistsError(f"Output exists: {out}")
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    patients = sorted(cohort["development"] + cohort["test"] if split == "all" else cohort[split])
    protocols = {pid: json.loads((protocols_dir / f"{pid}.json").read_text(encoding="utf-8")) for pid in PROTOCOLS}
    synonyms = json.loads((protocols_dir.parent / "data/synonyms.json").read_text(encoding="utf-8"))
    med_codes = tuple(sorted({r["code"] for r in synonyms["lisinopril"]}))
    if not med_codes:
        raise ValueError("lisinopril terminology is empty")
    conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    out.parent.mkdir(parents=True, exist_ok=True)
    counts = {pid: {"eligible": 0, "ineligible": 0, "pending_review": 0} for pid in PROTOCOLS}
    with out.open("w", encoding="utf-8") as destination:
        for patient_id in patients:
            packet = patient_packet(conn, patient_id, med_codes)
            packet["med_codes"] = med_codes
            for pid, proto in protocols.items():
                criteria = []
                for item in proto["criteria"]:
                    cid = item["criterion_id"]
                    st, ev, reason, codes, tables = classify(pid, cid, packet)
                    criteria.append({"criterion_id": cid, "status": st, "reason": reason,
                                     "evidence": ev, "coverage": {"codes_searched": list(codes),
                                      "tables_queried": list(tables), "exhaustive": True, "gap_note": ""}})
                statuses = {c["criterion_id"]: c["status"] for c in criteria}
                if "insufficient" in statuses.values():
                    decision = "pending_review"
                elif any((item["kind"] == "inclusion" and statuses[item["criterion_id"]] in ("not_met", "expired"))
                         or (item["kind"] == "exclusion" and statuses[item["criterion_id"]] == "met")
                         for item in proto["criteria"]):
                    decision = "ineligible"
                else:
                    decision = "eligible"
                counts[pid][decision] += 1
                output = {"patient_id": patient_id, "protocol_id": pid, "arm": "S", "model": "fixed-sql",
                          "decision": decision, "criteria": criteria,
                          "missing_docs": [f"需补证据以判定 {c['criterion_id']}" for c in criteria if c["status"] == "insufficient"],
                          "trace": {"steps": [{"step": 0, "name": "fixed_sql_p1", "summary": "独立 SQL 规则基线"}],
                                    "token_usage": {"prompt": 0, "completion": 0}}}
                destination.write(json.dumps(output, ensure_ascii=False) + "\n")
    conn.close()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--protocols-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--split", choices=("all", "development", "test"), default="all")
    args = parser.parse_args()
    print(json.dumps(run(args.db, args.cohort, args.protocols_dir, args.out, args.split), ensure_ascii=False, indent=2))
