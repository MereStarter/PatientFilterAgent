"""Fixed free-text baseline for the v2 protocols; no patient SQLite input."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_realistic_truth import AS_OF, DEPENDENCIES, WINDOW_12M, WINDOW_90D, check
from src.agent.fixed_text import _cov, _ev_cond, _ev_enc, _ev_med, _ev_obs, _parse
from src.agent.protocol import load_protocol


def note_db(data):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE observations(patient_id TEXT, code TEXT, date TEXT, observation_id INTEGER,
                                  value TEXT, value_numeric REAL, units TEXT);
        CREATE TABLE conditions(patient_id TEXT, code TEXT, start TEXT, stop TEXT);
        CREATE TABLE medications(patient_id TEXT, start TEXT, stop TEXT, description TEXT);
        CREATE TABLE encounters(patient_id TEXT, encounter_class TEXT, start TEXT);
    """)
    pid = "note-patient"
    for code, rows in data["obs"].items():
        db.executemany("INSERT INTO observations VALUES (?,?,?,?,?,?,?)",
                       [(pid, code, r["date"], i, r.get("value"), r.get("numeric"), r.get("units"))
                        for i, r in enumerate(rows, 1)])
    for r in data["cond"]:
        m = re.search(r"(?:resolution date|resolved|ended)\s+(\d{4}-\d{2}-\d{2})", r["text"], re.I)
        db.execute("INSERT INTO conditions VALUES (?,?,?,?)",
                   (pid, r["code"], r["date"], m.group(1) if m else None))
    for r in data["meds"]:
        m = re.search(r"(?:stop date|stopped|ended)\s+(\d{4}-\d{2}-\d{2})", r["text"], re.I)
        db.execute("INSERT INTO medications VALUES (?,?,?,?)",
                   (pid, r["date"], m.group(1) if m else None, r["desc"]))
    for r in data["enc"]:
        db.execute("INSERT INTO encounters VALUES (?,?,?)", (pid, r["klass"], r["date"]))
    return db, pid


def evidence(data, proto, cid):
    deps = DEPENDENCIES.get(proto, {}).get(cid, [])
    found = []
    for code in deps:
        rows = sorted((r for r in data["obs"].get(code, []) if WINDOW_12M <= r["date"] <= AS_OF.isoformat()),
                      key=lambda r: (r["date"], r.get("obs_id", 0)), reverse=True)
        found.extend(_ev_obs(r) for r in rows[:2])
    if proto == "PROTO-TRIAL-OBESITY-R1" and cid == "INC-02":
        found.extend(_ev_cond(r) for r in data["cond"] if r["code"] == "59621000")
    if cid in ("EXC-01", "INC-02") and not deps:
        found.extend(_ev_cond(r) for r in data["cond"] if r["code"] == "59621000")
    if proto in ("PROTO-TRIAL-HEALTHY-R1", "PROTO-TRIAL-OBESITY-R1", "PROTO-TRIAL-HTN-R1", "PROTO-HARD-METABOLIC-R1") and cid in ("EXC-02", "INC-04"):
        found.extend(_ev_med(r) for r in data["meds"] if "lisinopril" in r["desc"].lower() or
                     "phentermine" in r["desc"].lower() or "orlistat" in r["desc"].lower())
    if cid in ("EXC-01", "EXC-02") and proto in ("PROTO-HARD-BP-TREND-R1", "PROTO-HARD-INSURANCE-R1"):
        found.extend(_ev_enc(r) for r in data["enc"] if r["klass"] in ("emergency", "inpatient"))
    return found[:4]


def run_one(patient_id, proto, notes_dir, data=None):
    data = data if data is not None else _parse(notes_dir, patient_id)
    db, pid = note_db(data)
    birth = data["dob"]
    results = []
    for item in proto["criteria"]:
        cid = item["criterion_id"]
        deps = DEPENDENCIES.get(proto["protocol_id"], {}).get(cid, [])
        window_start = WINDOW_90D if (proto["protocol_id"], cid) == ("PROTO-HARD-BP-TREND-R1", "EXC-01") else WINDOW_12M
        if birth is None and item["category"] == "demographic":
            status = "insufficient"
        elif any(not any(window_start <= r["date"] <= AS_OF.isoformat() for r in data["obs"].get(code, [])) for code in deps):
            status = "insufficient"
        else:
            status = check(db, pid, birth or "1900-01-01", proto["protocol_id"], cid)
        results.append({"criterion_id": cid, "status": status,
                        "reason": "固定文本规则按完整可见文书重算；" + ("缺少所需测量" if status == "insufficient" else f"状态 {status}"),
                        "evidence": evidence(data, proto["protocol_id"], cid),
                        "coverage": _cov(data, tuple(deps))})
    db.close()
    status = {r["criterion_id"]: r["status"] for r in results}
    if "insufficient" in status.values():
        decision = "pending_review"
    elif any((item["kind"] == "inclusion" and status[item["criterion_id"]] in ("not_met", "expired")) or
             (item["kind"] == "exclusion" and status[item["criterion_id"]] == "met") for item in proto["criteria"]):
        decision = "ineligible"
    else:
        decision = "eligible"
    return {"patient_id": patient_id, "protocol_id": proto["protocol_id"], "arm": "S",
            "decision": decision, "criteria": results,
            "missing_docs": [f"需补充 {r['criterion_id']} 相关资料" for r in results if r["status"] == "insufficient"],
            "trace": {"model_calls": 0, "documents_count": len(data["docs"]), "gate": True}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--notes-dir", type=Path, required=True)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    pairs = sorted({(r["patient_id"], r["protocol_id"]) for r in truth["records"]})
    protocols = {pid: load_protocol(ROOT / "protocols_realistic" / f"{pid}.json") for _, pid in pairs}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        previous_id, parsed = None, None
        for patient_id, proto_id in pairs:
            if patient_id != previous_id:
                parsed = _parse(args.notes_dir, patient_id)
                previous_id = patient_id
            f.write(json.dumps(run_one(patient_id, protocols[proto_id], args.notes_dir, parsed), ensure_ascii=False) + "\n")
    print(f"wrote {len(pairs)} fixed-text rows")


if __name__ == "__main__":
    main()
