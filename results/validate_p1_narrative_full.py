"""Verify every source row in the complete varied-text corpus."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "text_main_ce8b789"))
from build_text_test import AS_OF, CUTOFF, SPECS, sha, value


def check(db_path: Path, cohort_path: Path, removed_path: Path, outdir: Path,
          split: str = "test") -> dict:
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    manifest = json.loads((outdir / "manifest.json").read_text(encoding="utf-8"))
    provenance = json.loads((outdir / "provenance.json").read_text(encoding="utf-8"))
    ids = set(cohort[split])
    assert len(ids) == manifest["patient_count"] == (106 if split == "test" else 20)
    assert manifest["version"] == "p1-narrative-full-v1"
    assert manifest["split"] == split and manifest["as_of"] == AS_OF
    assert manifest["source_db_sha256"] == sha(db_path)
    assert manifest["cohort_sha256"] == sha(cohort_path)
    assert len(manifest["notes"]) == manifest["document_count"] == len(provenance)
    assert len({x["path"] for x in manifest["notes"]}) == len(manifest["notes"])
    hidden = {f"observations.observation_id={x['observation_id']}" for x in
              json.loads(removed_path.read_text(encoding="utf-8"))["removed"]}

    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    expected = {table: set() for table in SPECS}
    expected_encounters = set()
    expected_person = set()
    try:
        for patient in ids:
            expected_person.add(f"patients.patient_id={patient}")
            expected_encounters.update(
                f"encounters.encounter_id={row['encounter_id']}" for row in db.execute(
                    "SELECT encounter_id FROM encounters WHERE patient_id=? AND start<?", (patient, CUTOFF)))
            for table, (key, day_field) in SPECS.items():
                expected[table].update(
                    f"{table}.{key}={row[key]}" for row in db.execute(
                        f"SELECT {key} FROM {table} WHERE patient_id=? AND {day_field}<?",
                        (patient, CUTOFF)))

        counts = Counter()
        cited = Counter()
        note_encounters = set()
        for item in manifest["notes"]:
            patient = item["patient_id"]
            assert patient in ids and item["date"] <= AS_OF
            path = outdir / item["path"]
            assert path.suffix == ".txt" and sha(path) == item["sha256"]
            text = path.read_text(encoding="utf-8")
            person = db.execute("SELECT birthdate FROM patients WHERE patient_id=?", (patient,)).fetchone()
            assert person and f"Date of birth: {person['birthdate']}" in text
            born = date.fromisoformat(person["birthdate"])
            visited = date.fromisoformat(item["date"])
            age = visited.year - born.year - ((visited.month, visited.day) < (born.month, born.day))
            assert f"Age at encounter: {age} y/o" in text
            assert patient in text
            span_info = provenance[item["note_id"]]
            assert span_info["path"] == item["path"]
            counts[item["kind"]] += 1
            if item["kind"] == "visit_record":
                note_encounters.add(f"encounters.encounter_id={item['encounter_id']}")
            else:
                assert item["kind"] == "registration"
            prior_end = 0
            for span in span_info["spans"]:
                start, end = span["start"], span["end"]
                assert prior_end <= start < end <= len(text)
                prior_end = end
                snippet = text[start:end]
                for source in span["source_rows"]:
                    assert source not in hidden
                    table_key, source_id = source.split("=", 1)
                    table, key = table_key.split(".", 1)
                    assert table in (*SPECS, "patients", "encounters")
                    expected_key = SPECS[table][0] if table in SPECS else ("patient_id" if table == "patients" else "encounter_id")
                    assert key == expected_key
                    row = db.execute(f"SELECT * FROM {table} WHERE {key}=?", (source_id,)).fetchone()
                    assert row and row["patient_id"] == patient
                    if table in SPECS:
                        assert source in expected[table]
                        if row["description"]:
                            assert value(row["description"]) in snippet
                        if row[SPECS[table][1]]:
                            assert row[SPECS[table][1]] in snippet
                        if table in ("conditions", "medications", "procedures") and row["stop"] and row["stop"][:10] <= AS_OF:
                            assert row["stop"] in snippet
                        if table == "observations":
                            assert value(row["value"]) in snippet
                            if row["units"]:
                                assert value(row["units"]) in snippet
                            assert (item["kind"] == "registration") == (row["code"] == "76437-3")
                        else:
                            assert item["kind"] == "visit_record"
                        cited[source] += 1
                    elif table == "patients":
                        assert source in expected_person
                    else:
                        assert source in expected_encounters
                        assert item["encounter_id"] == source_id
        assert note_encounters == expected_encounters
        for table in SPECS:
            assert {key for key in cited if key.startswith(table + ".")} == expected[table], table
            assert all(cited[key] == 1 for key in expected[table]), table
            assert manifest["source_rows_by_table"][table] == len(expected[table])
        assert manifest["source_rows_by_table"]["patients"] == len(expected_person)
        assert manifest["source_rows_by_table"]["encounters"] == len(expected_encounters)
        assert dict(counts) == manifest["documents_by_kind"]
        return {"patients": len(ids), "visit_records": len(note_encounters),
                "registration_records": counts["registration"],
                "source_rows_verified": sum(len(x) for x in expected.values()) + len(expected_encounters) + len(expected_person),
                "hidden_observation_refs": 0}
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--removed", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), default="test")
    args = parser.parse_args()
    print(json.dumps(check(args.db, args.cohort, args.removed, args.outdir, args.split), indent=2))
