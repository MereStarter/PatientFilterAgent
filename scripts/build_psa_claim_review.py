"""Build and adjudicate synthetic Medicare G0103 claim-review cases.

Policy: CMS NCD 210.1 v2 and Claims Processing Manual ch.18 §50.
This is a deterministic educational simulation, not a payment system.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

SERVICE_DATE = date(2026, 12, 15)
QUALIFIED = {"MD", "DO", "PA", "NP", "CNS", "CNM"}


def sha_rank(patient_id: str) -> str:
    return hashlib.sha256(("P1-PSA-CLAIM-20261220:" + patient_id).encode()).hexdigest()


def birthday50(birth: str) -> date:
    b = date.fromisoformat(birth)
    try:
        return date(b.year + 50, b.month, b.day)
    except ValueError:  # February 29
        return date(b.year + 50, 2, 28)


def claim_status(case: dict) -> dict[str, str]:
    """Criterion truth from a claim evidence packet (no Agent/LLM output)."""
    result: dict[str, str] = {}
    def inc(cid: str, values: tuple, test):
        result[cid] = "insufficient" if any(v is None for v in values) else "met" if test() else "not_met"
    inc("INC-01", (case["hcpcs_code"],), lambda: case["hcpcs_code"] == "G0103")
    inc("INC-02", (case["diagnosis_code"],), lambda: case["diagnosis_code"] == "Z12.5")
    inc("INC-03", (case["sex"],), lambda: case["sex"] == "M")
    inc("INC-04", (case["birthdate"],), lambda: date.fromisoformat(case["service_date"]) > birthday50(case["birthdate"]))
    inc("INC-05", (case["part_b_active"],), lambda: case["part_b_active"] is True)
    inc("INC-06", (case["order_provider_type"], case["order_documented"], case["orderer_manages_result"]),
        lambda: case["order_provider_type"] in QUALIFIED and case["order_documented"] is True and case["orderer_manages_result"] is True)
    inc("INC-07", (case["service_performed"],), lambda: case["service_performed"] is True)
    if case["prior_history_complete"] is not True or case["prior_covered_g0103_date"] == "UNKNOWN":
        result["EXC-01"] = "insufficient"
    elif not case["prior_covered_g0103_date"]:
        result["EXC-01"] = "not_met"
    else:
        previous = date.fromisoformat(case["prior_covered_g0103_date"])
        current = date.fromisoformat(case["service_date"])
        months = (current.year - previous.year) * 12 + current.month - previous.month
        result["EXC-01"] = "met" if months < 12 else "not_met"
    return result


def decision(statuses: dict[str, str]) -> str:
    if "insufficient" in statuses.values():
        return "pending_review"
    if any(v == "not_met" for k, v in statuses.items() if k.startswith("INC")) or statuses["EXC-01"] == "met":
        return "ineligible"
    return "eligible"


def active_payer(transitions: list[dict], names: dict[str, str], patient: str) -> str:
    d = SERVICE_DATE.isoformat()
    matches = [r for r in transitions if r["PATIENT"] == patient and r["START_DATE"][:10] <= d < r["END_DATE"][:10]]
    if not matches:
        return "NO_ACTIVE_TRANSITION"
    latest = max(matches, key=lambda r: r["START_DATE"])
    return names[latest["PAYER"]]


def build(db_path: Path, cohort_path: Path, csv_dir: Path, outdir: Path):
    outdir.mkdir(parents=True, exist_ok=True)
    targets = [outdir / n for n in ("psa_claims_full.jsonl", "psa_claims_visible.jsonl", "psa_claims_ground_truth.json", "psa_claims_missing.json", "psa_claims_summary.json")]
    if any(p.exists() for p in targets):
        raise FileExistsError("Claim-review output already exists; choose an empty output directory")
    conn = sqlite3.connect(db_path)
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    ids = cohort["development"] + cohort["test"]
    with (csv_dir / "payer_transitions.csv").open(encoding="utf-8-sig", newline="") as f:
        transitions = list(csv.DictReader(f))
    with (csv_dir / "payers.csv").open(encoding="utf-8-sig", newline="") as f:
        names = {r["Id"]: r["NAME"] for r in csv.DictReader(f)}
    people = {}
    for patient in ids:
        row = conn.execute("SELECT birthdate,gender FROM patients WHERE patient_id=?", (patient,)).fetchone()
        payer = active_payer(transitions, names, patient)
        people[patient] = (row[0], row[1], payer)
    base = sorted((p for p, (birth, sex, payer) in people.items() if sex == "M" and SERVICE_DATE > birthday50(birth) and payer in ("Medicare", "Dual Eligible")), key=sha_rank)
    base_index = {p: i for i, p in enumerate(base)}
    cases = []
    for patient in sorted(ids):
        birth, sex, payer = people[patient]
        case = {
            "claim_id": "PSA-" + patient,
            "patient_id": patient,
            "service_date": SERVICE_DATE.isoformat(),
            "hcpcs_code": "G0103",
            "diagnosis_code": "Z12.5",
            "sex": sex,
            "birthdate": birth,
            "payer_name": payer,
            "part_b_active": payer in ("Medicare", "Dual Eligible"),
            "part_b_evidence_provenance": "synthetic assumption from Synthea active payer transition",
            "order_provider_type": "MD",
            "order_documented": True,
            "orderer_manages_result": True,
            "service_performed": True,
            "prior_history_complete": True,
            "prior_covered_g0103_date": None,
        }
        if patient in base_index:
            mode = base_index[patient] % 5
            if mode == 3:
                case["prior_covered_g0103_date"] = "2026-05-10"  # within prohibited interval
            elif mode == 4:
                case["diagnosis_code"] = "Z00.00"  # not prostate screening code
            elif mode == 2:
                case["prior_covered_g0103_date"] = "2025-11-20"  # >=12 calendar months
        else:
            code = int(sha_rank(patient)[0:4], 16)
            if code % 11 == 0:
                case["hcpcs_code"] = "G0102"  # different service; outside G0103 pathway
            if code % 13 == 0:
                case["order_provider_type"] = "OTHER"
            if code % 17 == 0:
                case["order_documented"] = False
        cases.append(case)
    hidden = {}
    # 12 complete-oracle cases with missing visible claim evidence, split across evidence types.
    candidates = sorted(ids, key=sha_rank)
    for i, patient in enumerate(candidates[:12]):
        hidden[patient] = ("part_b_active", "order_documented", "prior_history_complete")[i % 3]
    full_lines = []
    visible_lines = []
    truth = []
    missing = []
    for case in cases:
        full_status = claim_status(case)
        full_decision = decision(full_status)
        if full_decision == "pending_review":
            raise ValueError(f"Full claim evidence incomplete: {case['claim_id']}")
        visible = dict(case)
        field = hidden.get(case["patient_id"])
        if field:
            visible[field] = None
            missing.append({"claim_id": case["claim_id"], "patient_id": case["patient_id"], "field": field, "full_value": case[field]})
        visible_status = claim_status(visible)
        truth.append({"claim_id": case["claim_id"], "patient_id": case["patient_id"], "protocol_id": "PROTO-MEDICARE-PSA-CLAIM-001", "true_decision": full_decision, "evidence_sufficient": field is None, "expected": decision(visible_status), "criteria": visible_status, "missing_reason": f"Visible claim omits {field}" if field else ""})
        full_lines.append(json.dumps(case, ensure_ascii=False))
        visible_lines.append(json.dumps(visible, ensure_ascii=False))
    (outdir / "psa_claims_full.jsonl").write_text("\n".join(full_lines) + "\n", encoding="utf-8")
    (outdir / "psa_claims_visible.jsonl").write_text("\n".join(visible_lines) + "\n", encoding="utf-8")
    (outdir / "psa_claims_ground_truth.json").write_text(json.dumps({"version": "1.0-claim", "records": truth}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (outdir / "psa_claims_missing.json").write_text(json.dumps({"rule": "12 lowest SHA-256 patient ranks; cycle through part_b_active, order_documented, prior_history_complete", "records": missing}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {"claims": len(cases), "base_age_sex_payer_candidates": len(base), "true_decision": dict(Counter(r["true_decision"] for r in truth)), "expected": dict(Counter(r["expected"] for r in truth)), "missing_evidence_cases": len(missing), "policy_version": "CMS NCD 210.1 v2, effective 2006-06-19", "service_date": SERVICE_DATE.isoformat()}
    (outdir / "psa_claims_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    conn.close()
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--cohort", type=Path, required=True)
    ap.add_argument("--csv-dir", type=Path, required=True)
    ap.add_argument("--outdir", type=Path, required=True)
    args = ap.parse_args()
    print(json.dumps(build(args.db, args.cohort, args.csv_dir, args.outdir), ensure_ascii=False, indent=2))
