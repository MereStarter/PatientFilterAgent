"""Validate text note files and their private provenance against visible P1 EHR."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

PK = {"encounters": "encounter_id", "conditions": "condition_id",
      "medications": "medication_id", "procedures": "procedure_id",
      "observations": "observation_id", "patients": "patient_id"}


def check(db_path: Path, cohort_path: Path, outdir: Path, removed_path: Path) -> dict:
    manifest = json.loads((outdir/"manifest.json").read_text(encoding="utf-8"))
    provenance = json.loads((outdir/"provenance.json").read_text(encoding="utf-8"))
    ids = set(json.loads(cohort_path.read_text(encoding="utf-8"))["development"])
    removed = json.loads(removed_path.read_text(encoding="utf-8"))["removed"]
    hidden = {f"observations.observation_id={r['observation_id']}" for r in removed}
    assert manifest["source_db_sha256"] == hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert manifest["cohort_sha256"] == hashlib.sha256(cohort_path.read_bytes()).hexdigest()
    assert set(x["patient_id"] for x in manifest["notes"]) == ids
    assert len(manifest["notes"]) == len(set(x["path"] for x in manifest["notes"]))
    assert len(manifest["notes"]) == len(provenance)
    per_patient = Counter()
    spans = 0
    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        for item in manifest["notes"]:
            patient = item["patient_id"]
            per_patient[patient] += 1
            path = outdir/item["path"]
            txt = path.read_text(encoding="utf-8")
            assert path.suffix == ".txt" and txt.strip()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"]
            assert item["date"] <= manifest["as_of"]
            note = provenance[item["note_id"]]
            assert note["path"] == item["path"]
            assert note["spans"]
            for span in note["spans"]:
                snippet = txt[span["start"]:span["end"]]
                assert snippet and span["source_rows"]
                for source in span["source_rows"]:
                    assert source not in hidden, source
                    table, rest = source.split(".",1)
                    key, value = rest.split("=",1)
                    assert table in PK and key == PK[table]
                    row = db.execute(f"SELECT * FROM {table} WHERE {key}=?",(value,)).fetchone()
                    assert row is not None, source
                    assert row["patient_id"] == patient, source
                    if table == "observations":
                        assert row["value"] in snippet, source
                spans += 1
    finally:
        db.close()
    assert all(n >= 3 for n in per_patient.values())
    return {"patients":len(ids),"notes":len(manifest["notes"]),"spans":spans,
            "discharge_summaries":sum(x["kind"]=="discharge_summary" for x in manifest["notes"]),
            "hidden_observation_refs":0}


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",type=Path,default=Path("data/p1/ehr.sqlite"))
    p.add_argument("--cohort",type=Path,default=Path("data/p1/cohort.json"))
    p.add_argument("--removed",type=Path,default=Path("data/p1/removed.json"))
    p.add_argument("--outdir",type=Path,default=Path("data/p1_text_dev"))
    a=p.parse_args()
    print(json.dumps(check(a.db,a.cohort,a.outdir,a.removed),ensure_ascii=False,indent=2))
