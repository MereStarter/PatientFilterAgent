"""Build a reproducible P0 BP screening smoke set from Synthea records."""
import argparse
import json
import shutil
import sqlite3
from pathlib import Path

AS_OF = "2026-12-15"
WINDOW_START = "2025-12-15"
CODE = "8480-6"


def build(full: Path, visible: Path, truth: Path, manifest: Path):
    for path in (visible, truth, manifest):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(full, visible)
    src = sqlite3.connect(full)
    dst = sqlite3.connect(visible)
    query = """
        SELECT p.patient_id, o.observation_id, o.date, o.value_numeric
        FROM patients p JOIN observations o ON o.patient_id=p.patient_id
        WHERE p.birthdate <= '2008-12-15'
          AND (p.deathdate IS NULL OR p.deathdate > :as_of)
          AND o.code=:code AND o.units='mm[Hg]'
          AND o.value_numeric IS NOT NULL
          AND o.date BETWEEN :start AND :as_of
        ORDER BY p.patient_id, o.date DESC, o.observation_id DESC
    """
    latest = {}
    for patient, row_id, date, value in src.execute(query, {"as_of": AS_OF, "start": WINDOW_START, "code": CODE}):
        latest.setdefault(patient, (row_id, date, value))
    eligible = sorted(p for p, (_, _, value) in latest.items() if value < 140)
    if len(eligible) < 2 or not any(value >= 140 for _, _, value in latest.values()):
        raise ValueError("Pilot CSV lacks the required positive and negative cases")
    hidden = set(eligible[:2])
    removed = []
    with dst:
        for patient in sorted(hidden):
            source_rows = dst.execute(
                "SELECT observation_id, date, value_numeric FROM observations "
                "WHERE patient_id=? AND code=? AND units='mm[Hg]' "
                "AND date BETWEEN ? AND ?",
                (patient, CODE, WINDOW_START, AS_OF),
            ).fetchall()
            removed.extend({"patient_id": patient, "observation_id": row_id, "date": date,
                            "value_numeric": value} for row_id, date, value in source_rows)
            dst.execute(
                "DELETE FROM observations WHERE patient_id=? AND code=? AND units='mm[Hg]' "
                "AND date BETWEEN ? AND ?",
                (patient, CODE, WINDOW_START, AS_OF),
            )
    records = []
    for patient, (row_id, date, value) in sorted(latest.items()):
        missing = patient in hidden
        records.append({
            "patient_id": patient, "protocol_id": "PROTO-BP-001",
            "true_decision": "eligible" if value < 140 else "ineligible",
            "evidence_sufficient": not missing,
            "criteria": {"INC-01": "met", "INC-02": "insufficient" if missing else "met",
                         "EXC-01": "insufficient" if missing else ("met" if value >= 140 else "not_met")},
            "missing_reason": "筛选时间窗内的收缩压记录已从可见库删去" if missing else "",
        })
    truth.write_text(json.dumps({"version": "1.0", "records": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest.write_text(json.dumps({"as_of": AS_OF, "window_start": WINDOW_START,
                                    "rule": "Remove all in-window systolic observations for the two smallest eligible patient IDs",
                                    "removed": removed}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    src.close()
    dst.close()
    return {"patients": len(records), "eligible": sum(r["true_decision"] == "eligible" for r in records),
            "ineligible": sum(r["true_decision"] == "ineligible" for r in records),
            "pending_review_expected": len(hidden), "removed_observations": len(removed)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("full", "visible", "truth", "manifest"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.full, args.visible, args.truth, args.manifest), indent=2))
