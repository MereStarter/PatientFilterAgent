"""Validate the clinical-style notes against frozen source text and visible EHR."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

from build_p1_text_style import parse, sha
from build_p1_clinical_text import cleaned, measurements


def refs(spans: list[dict]) -> Counter:
    return Counter(ref for span in spans for ref in span["source_rows"])


def covered_body(text: str, spans: list[dict]) -> bool:
    mask = bytearray(len(text))
    end = 0
    for span in spans:
        start, stop = span["start"], span["end"]
        if not 0 <= end <= start < stop <= len(text):
            return False
        mask[start:stop] = bytes([1]) * (stop - start)
        end = stop
    outside = "".join(char for i, char in enumerate(text) if not mask[i]).strip()
    return outside in ("PROGRESS NOTE", "CLINICAL NOTE", "VISIT NOTE",
                       "DISCHARGE RECORD EXCERPT", "HOSPITAL DISCHARGE EXCERPT",
                       "REGISTRATION ENTRY")


def check(source_dir: Path, db_path: Path, outdir: Path) -> dict:
    source = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest = json.loads((outdir / "manifest.json").read_text(encoding="utf-8"))
    original_refs = json.loads((source_dir / "provenance.json").read_text(encoding="utf-8"))
    current_refs = json.loads((outdir / "provenance.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "p1-clinical-text-dev-v1"
    assert manifest["source_note_manifest_sha256"] == sha(source_dir / "manifest.json")
    assert manifest["source_db_sha256"] == source["source_db_sha256"] == sha(db_path)
    assert manifest["patient_count"] == source["patient_count"] == 20
    assert manifest["cohort_sha256"] == source["cohort_sha256"]
    assert manifest["as_of"] == source["as_of"] and manifest["split"] == "development"
    by_id = {x["note_id"]: x for x in manifest["notes"]}
    assert len(by_id) == manifest["note_count"] == len(current_refs)
    assert len({x["path"] for x in manifest["notes"]}) == len(by_id)
    assert set(by_id) == set(current_refs)
    assert manifest["by_kind"]["visit_note"] == 80
    assert manifest["by_kind"]["discharge_summary"] == 6
    assert manifest["by_kind"]["registration"] == 51
    style_counts = Counter()
    prior_spans = 0
    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        for item in manifest["notes"]:
            path = outdir / item["path"]
            assert sha(path) == item["sha256"]
            text = path.read_text(encoding="utf-8")
            spans = current_refs[item["note_id"]]["spans"]
            assert current_refs[item["note_id"]]["path"] == item["path"]
            assert covered_body(text, spans), item["note_id"]
            style_counts[item["style_id"]] += 1
        assert dict(style_counts) == manifest["style_counts"]
        for old in source["notes"]:
            note_id = old["note_id"]
            clinical = by_id[note_id]
            assert clinical["path"] == old["path"]
            assert clinical["source_note_sha256"] == old["sha256"]
            assert clinical["kind"] == old["kind"] and clinical["date"] == old["date"]
            assert clinical["patient_id"] == old["patient_id"]
            base_path = source_dir / old["path"]
            assert sha(base_path) == old["sha256"]
            parts = parse(base_path.read_text(encoding="utf-8"), original_refs[note_id]["spans"])
            text = (outdir / clinical["path"]).read_text(encoding="utf-8")
            assert "Primary insurance" not in text and "primary insurance" not in text
            patient, age, sex, day, _ = parts["header"]
            for fact in (patient, age, sex, day):
                assert fact in text, (note_id, fact)
            context = parts["encounter"]
            for fact in context[1:-1]:
                assert fact.lower() in text.lower(), (note_id, fact)
            for name in ("conditions", "medications", "procedures"):
                if name in parts:
                    for fact in parts[name][0].split("; "):
                        assert fact in text, (note_id, name, fact)
            if "measurements" in parts:
                assert measurements(parts["measurements"][0]) in text, note_id
            encounter = db.execute("SELECT patient_id, reason_description FROM encounters WHERE encounter_id=?",
                                   (old["encounter_id"],)).fetchone()
            assert encounter and encounter["patient_id"] == patient
            if encounter["reason_description"]:
                assert cleaned(encounter["reason_description"]) in text, note_id
            old_row_refs = refs(original_refs[note_id]["spans"])
            if "insurance" in parts:
                old_row_refs.subtract(parts["insurance"][1])
                registration_id = note_id + ":registration"
                admin = by_id[registration_id]
                assert admin["kind"] == "registration" and admin["source_note_id"] == note_id
                assert admin["patient_id"] == patient and admin["date"] == day
                admin_text = (outdir / admin["path"]).read_text(encoding="utf-8")
                assert parts["insurance"][0] in admin_text
                assert refs(current_refs[registration_id]["spans"]) == Counter(parts["header"][4] + parts["insurance"][1])
            else:
                assert note_id + ":registration" not in by_id
            new_row_refs = refs(current_refs[note_id]["spans"])
            assert all(new_row_refs[key] >= count for key, count in old_row_refs.items() if count > 0), note_id
            extra = new_row_refs - old_row_refs
            for source_ref, count in extra.items():
                table, rest = source_ref.split(".", 1)
                key, value = rest.split("=", 1)
                if table == "observations":
                    row = db.execute("SELECT patient_id, date, value FROM observations WHERE observation_id=?",
                                     (value,)).fetchone()
                    assert row and row["patient_id"] == patient and row["date"] < day
                    assert row["date"] in text and row["value"] in text
                    prior_spans += count
                else:
                    assert table == "encounters" and key == "encounter_id"
                    assert value == old["encounter_id"]
    finally:
        db.close()
    return {"patients": 20, "clinical_notes": 86, "registration_entries": 51,
            "total_documents": len(by_id), "prior_observation_refs": prior_spans,
            "facts_preserved": True, "styles": dict(style_counts)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, default=Path("data/p1_text_dev"))
    ap.add_argument("--db", type=Path, default=Path("data/p1/ehr.sqlite"))
    ap.add_argument("--outdir", type=Path, default=Path("data/p1_clinical_text_dev"))
    args = ap.parse_args()
    print(json.dumps(check(args.source_dir, args.db, args.outdir), ensure_ascii=False, indent=2))
