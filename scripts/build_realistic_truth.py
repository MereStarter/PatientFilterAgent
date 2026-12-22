"""Independent oracle for the source-inspired P1 text protocol set.

The full database is used only here for true_decision. Visible statuses use the
visible database and the frozen removal list; neither database enters Agent input.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2026, 12, 15)
WINDOW_12M = "2025-12-15"
WINDOW_6M = "2026-06-15"
WINDOW_90D = (AS_OF - timedelta(days=90)).isoformat()
WINDOW_8W = (AS_OF - timedelta(weeks=8)).isoformat()
WINDOW_12W = (AS_OF - timedelta(weeks=12)).isoformat()


def age(birth: str) -> int:
    b = date.fromisoformat(birth)
    return AS_OF.year - b.year - ((AS_OF.month, AS_OF.day) < (b.month, b.day))


@lru_cache(maxsize=None)
def observations(db, pid, code, start=WINDOW_12M, unit=None):
    q = "SELECT date, observation_id, value, value_numeric FROM observations WHERE patient_id=? AND code=? AND substr(date,1,10) BETWEEN ? AND ?"
    args = [pid, code, start, AS_OF.isoformat()]
    if unit:
        q += " AND units=? AND value_numeric IS NOT NULL"
        args.append(unit)
    q += " ORDER BY date DESC, observation_id DESC"
    return db.execute(q, args).fetchall()


def recent_two_distinct(rows):
    found, dates = [], set()
    for row in rows:
        day = row[0][:10]
        if day not in dates:
            found.append(row)
            dates.add(day)
        if len(found) == 2:
            break
    return found


@lru_cache(maxsize=None)
def htn(db, pid, active=False):
    q = "SELECT 1 FROM conditions WHERE patient_id=? AND code='59621000' AND substr(start,1,10)<=?"
    args = [pid, AS_OF.isoformat()]
    if active:
        q += " AND (stop IS NULL OR substr(stop,1,10)>=?)"
        args.append(AS_OF.isoformat())
    return db.execute(q + " LIMIT 1", args).fetchone() is not None


@lru_cache(maxsize=None)
def med_rows(db, pid, names):
    rows = db.execute("SELECT start,stop,description FROM medications WHERE patient_id=?", (pid,)).fetchall()
    return [(s[:10], e[:10] if e else None, d) for s, e, d in rows
            if any(name in d.lower() for name in names) and s[:10] <= AS_OF.isoformat()]


def washout(db, pid, names, cutoff):
    rows = med_rows(db, pid, names)
    if any(stop is None or stop > cutoff for _, stop, _ in rows):
        return "met"
    return "expired" if rows else "not_met"


@lru_cache(maxsize=None)
def encounter(db, pid, kind, start):
    return db.execute("SELECT 1 FROM encounters WHERE patient_id=? AND encounter_class=? AND substr(start,1,10) BETWEEN ? AND ? LIMIT 1",
                      (pid, kind, start, AS_OF.isoformat())).fetchone() is not None


def check(db, pid, birth, proto, cid):
    yes = lambda condition: "met" if condition else "not_met"
    a = age(birth)
    bmi = observations(db, pid, "39156-5", unit="kg/m2")
    bp = observations(db, pid, "8480-6", unit="mm[Hg]")
    insurance = observations(db, pid, "76437-3")
    latest_bmi = bmi[0][3] if bmi else None
    latest_bp = bp[0][3] if bp else None
    two_bp = recent_two_distinct(bp)
    two_bmi = recent_two_distinct(bmi)
    if proto == "PROTO-TRIAL-HEALTHY-R1":
        return {
            "INC-01": lambda: yes(25 <= a <= 75),
            "INC-02": lambda: yes(latest_bp is not None and 90 <= latest_bp < 140),
            "INC-03": lambda: yes(latest_bmi is not None and 18.5 <= latest_bmi <= 35),
            "EXC-01": lambda: yes(htn(db, pid)),
            "EXC-02": lambda: washout(db, pid, ("lisinopril",), WINDOW_8W),
        }[cid]()
    if proto == "PROTO-TRIAL-OBESITY-R1":
        return {
            "INC-01": lambda: yes(a >= 18),
            "INC-02": lambda: yes(latest_bmi is not None and (latest_bmi >= 30 or 27 <= latest_bmi < 30 and htn(db, pid))),
            "EXC-01": lambda: yes(latest_bp is not None and latest_bp >= 160),
            "EXC-02": lambda: washout(db, pid, ("phentermine", "orlistat"), WINDOW_12W),
        }[cid]()
    if proto == "PROTO-TRIAL-HTN-R1":
        meds = med_rows(db, pid, ("lisinopril",))
        return {
            "INC-01": lambda: yes(18 <= a <= 80),
            "INC-02": lambda: yes(htn(db, pid, active=True)),
            "INC-03": lambda: yes(len(two_bp) == 2 and 130 <= (two_bp[0][3] + two_bp[1][3]) / 2 < 180),
            "INC-04": lambda: yes(any(start <= (AS_OF-timedelta(weeks=4)).isoformat() and (stop is None or stop >= AS_OF.isoformat()) for start, stop, _ in meds)),
            "EXC-01": lambda: yes(latest_bp is not None and latest_bp >= 180),
        }[cid]()
    if proto == "PROTO-MEDICARE-IBT-R1":
        return {
            "INC-01": lambda: yes(a >= 18),
            "INC-02": lambda: yes(latest_bmi is not None and latest_bmi >= 30),
            "INC-03": lambda: yes(bool(insurance) and insurance[0][2] == "Medicare"),
        }[cid]()
    if proto == "PROTO-HARD-BP-TREND-R1":
        return {
            "INC-01": lambda: yes(40 <= a <= 75),
            "INC-02": lambda: yes(len(two_bp) == 2 and 130 <= (two_bp[0][3] + two_bp[1][3]) / 2 < 160),
            "EXC-01": lambda: yes(any(row[3] >= 180 for row in observations(db, pid, "8480-6", start=WINDOW_90D, unit="mm[Hg]"))),
            "EXC-02": lambda: yes(encounter(db, pid, "emergency", WINDOW_6M)),
        }[cid]()
    if proto == "PROTO-HARD-METABOLIC-R1":
        return {
            "INC-01": lambda: yes(a >= 18),
            "INC-02": lambda: yes(latest_bmi is not None and latest_bp is not None and latest_bmi >= 27 and latest_bp < 150),
            "EXC-01": lambda: yes(htn(db, pid, active=True)),
            "EXC-02": lambda: washout(db, pid, ("lisinopril",), WINDOW_8W),
        }[cid]()
    if proto == "PROTO-HARD-INSURANCE-R1":
        return {
            "INC-01": lambda: yes(bool(insurance) and insurance[0][2] == "Medicare"),
            "INC-02": lambda: yes(len(two_bmi) == 2 and two_bmi[0][3] >= 30 and two_bmi[0][3] >= two_bmi[1][3]),
            "EXC-01": lambda: yes(encounter(db, pid, "inpatient", WINDOW_12M)),
        }[cid]()
    raise ValueError((proto, cid))


DEPENDENCIES = {
    "PROTO-TRIAL-HEALTHY-R1": {"INC-02": ["8480-6"], "INC-03": ["39156-5"]},
    "PROTO-TRIAL-OBESITY-R1": {"INC-02": ["39156-5"], "EXC-01": ["8480-6"]},
    "PROTO-TRIAL-HTN-R1": {"INC-03": ["8480-6"], "EXC-01": ["8480-6"]},
    "PROTO-MEDICARE-IBT-R1": {"INC-02": ["39156-5"], "INC-03": ["76437-3"]},
    "PROTO-HARD-BP-TREND-R1": {"INC-02": ["8480-6"], "EXC-01": ["8480-6"]},
    "PROTO-HARD-METABOLIC-R1": {"INC-02": ["39156-5", "8480-6"]},
    "PROTO-HARD-INSURANCE-R1": {"INC-01": ["76437-3"], "INC-02": ["39156-5"]},
}


def build(full_path: Path, visible_path: Path, output: Path) -> dict:
    cohort = json.loads((ROOT / "data/p1/cohort.json").read_text(encoding="utf-8"))
    removed = json.loads((ROOT / "data/p1/removed.json").read_text(encoding="utf-8"))["removed"]
    hidden = {(r["patient_id"], r["code"], r["date"][:10]) for r in removed}
    specs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "protocols_realistic").glob("*.json"))]
    assert len(specs) == 7
    full = sqlite3.connect(f"file:{full_path.as_posix()}?mode=ro", uri=True)
    visible = sqlite3.connect(f"file:{visible_path.as_posix()}?mode=ro", uri=True)
    records = []
    for pid in sorted(cohort["development"] + cohort["test"]):
        birth = full.execute("SELECT birthdate FROM patients WHERE patient_id=?", (pid,)).fetchone()[0]
        for proto in specs:
            protocol_id = proto["protocol_id"]
            full_status = {}
            visible_status = {}
            missing = []
            for item in proto["criteria"]:
                cid = item["criterion_id"]
                full_status[cid] = check(full, pid, birth, protocol_id, cid)
                deps = DEPENDENCIES.get(protocol_id, {}).get(cid, [])
                window_start = WINDOW_90D if (protocol_id, cid) == ("PROTO-HARD-BP-TREND-R1", "EXC-01") else WINDOW_12M
                missing_window_evidence = any(not observations(visible, pid, code, start=window_start)
                                              for code in deps)
                hidden_window_evidence = any(key_pid == pid and code in deps and window_start <= day <= AS_OF.isoformat()
                                             for key_pid, code, day in hidden)
                if missing_window_evidence or hidden_window_evidence:
                    visible_status[cid] = "insufficient"
                    missing.append(cid)
                else:
                    visible_status[cid] = check(visible, pid, birth, protocol_id, cid)
            excluded = any((i["kind"] == "inclusion" and full_status[i["criterion_id"]] in ("not_met", "expired")) or
                           (i["kind"] == "exclusion" and full_status[i["criterion_id"]] == "met") for i in proto["criteria"])
            records.append({"patient_id": pid, "protocol_id": protocol_id,
                            "true_decision": "ineligible" if excluded else "eligible",
                            "evidence_sufficient": not missing, "criteria": visible_status,
                            "missing_reason": "窗口内相关观察证据不足：" + ",".join(missing) if missing else ""})
    full.close()
    visible.close()
    payload = {"version": "2.0-realistic-style", "as_of": AS_OF.isoformat(), "records": records}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"patients": len(cohort["development"]) + len(cohort["test"]),
            "protocols": len(specs), "records": len(records),
            "test_missing": sum(r["patient_id"] in cohort["test"] and not r["evidence_sufficient"] for r in records)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", type=Path, required=True)
    ap.add_argument("--visible", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "data/p1_realistic/ground_truth.json")
    args = ap.parse_args()
    print(json.dumps(build(args.full, args.visible, args.out), ensure_ascii=False))
