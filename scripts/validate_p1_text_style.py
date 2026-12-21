"""Check that style augmentation preserves every source-backed P1 note fact."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from build_p1_text_style import parse


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def flatten(spans: list[dict]) -> Counter:
    return Counter(row for span in spans for row in span["source_rows"])


def check(source_dir: Path, styled_dir: Path) -> dict:
    source = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    styled = json.loads((styled_dir / "manifest.json").read_text(encoding="utf-8"))
    source_refs = json.loads((source_dir / "provenance.json").read_text(encoding="utf-8"))
    styled_refs = json.loads((styled_dir / "provenance.json").read_text(encoding="utf-8"))
    assert styled["version"] == "p1-text-style-dev-v1"
    assert styled["source_note_manifest_sha256"] == sha(source_dir / "manifest.json")
    for key in ("patient_count", "note_count", "by_kind", "source_db_sha256", "cohort_sha256", "as_of", "split"):
        assert styled[key] == source[key], key
    before = {item["note_id"]: item for item in source["notes"]}
    after = {item["note_id"]: item for item in styled["notes"]}
    assert len(before) == len(after) == 86 and before.keys() == after.keys()
    assert set(source_refs) == set(styled_refs) == set(before)
    style_counts = Counter()
    changed = 0
    for note_id, item in before.items():
        updated = after[note_id]
        for key in ("note_id", "patient_id", "encounter_id", "kind", "date", "path"):
            assert item[key] == updated[key], (note_id, key)
        assert updated["style_id"] in ("visit_sections", "visit_narrative", "visit_compact",
                                       "discharge_sections", "discharge_narrative")
        assert updated["style_id"].startswith("discharge") == (updated["kind"] == "discharge_summary")
        style_counts[updated["style_id"]] += 1
        old_path = source_dir / item["path"]
        new_path = styled_dir / updated["path"]
        assert sha(old_path) == item["sha256"]
        assert sha(new_path) == updated["sha256"]
        old_text = old_path.read_text(encoding="utf-8")
        new_text = new_path.read_text(encoding="utf-8")
        changed += old_text != new_text
        old_spans = source_refs[note_id]["spans"]
        new_spans = styled_refs[note_id]["spans"]
        assert source_refs[note_id]["path"] == styled_refs[note_id]["path"] == item["path"]
        assert flatten(old_spans) == flatten(new_spans), note_id
        assert len(old_spans) == len(new_spans), note_id
        # Every substantive character beyond the title is covered by a span.
        covered = bytearray(len(new_text))
        previous_end = 0
        for span in new_spans:
            start, end = span["start"], span["end"]
            assert 0 <= previous_end <= start < end <= len(new_text), note_id
            assert new_text[start:end].strip(), note_id
            covered[start:end] = bytes([1]) * (end-start)
            previous_end = end
        outside = "".join(char for i, char in enumerate(new_text) if not covered[i]).strip()
        assert outside in ("ENCOUNTER NOTE", "CLINICAL VISIT RECORD", "OUTPATIENT NOTE",
                           "DISCHARGE SUMMARY", "HOSPITAL DISCHARGE NOTE"), note_id
        parts = parse(old_text, old_spans)
        patient, age, sex, day, _ = parts["header"]
        for token in (patient, age, sex, day):
            assert token in new_text, (note_id, token)
        for name in ("conditions", "insurance", "measurements", "medications", "procedures"):
            if name in parts:
                for fact in parts[name][0].split("; "):
                    assert fact in new_text, (note_id, name, fact)
        encounter = parts["encounter"]
        for token in encounter[1:-1]:
            assert token in new_text, (note_id, token)
    assert dict(style_counts) == styled["style_counts"]
    assert len(style_counts) == 5 and min(style_counts.values()) >= 2
    assert changed == len(before)
    return {"patients": styled["patient_count"], "notes": len(before),
            "facts_and_references_preserved": True, "notes_restyled": changed,
            "styles": dict(style_counts)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, default=Path("data/p1_text_dev"))
    ap.add_argument("--styled-dir", type=Path, default=Path("data/p1_text_style_dev"))
    args = ap.parse_args()
    print(json.dumps(check(args.source_dir, args.styled_dir), ensure_ascii=False, indent=2))
