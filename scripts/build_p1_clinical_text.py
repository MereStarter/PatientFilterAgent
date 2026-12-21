"""Build source-grounded clinical-style notes for the 20 P1 development patients.

Clinical prose uses only visible EHR facts. Insurance responses are placed in
separate registration entries instead of being presented as physician prose.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from build_p1_text_style import Note, natural_list, parse, sha


def cleaned(value: str) -> str:
    return re.sub(r"\s*\((?:procedure|finding|disorder|situation|regime/therapy|person)\)$",
                  "", value.rstrip("."), flags=re.IGNORECASE)


def measurements(payload: str) -> str:
    """Use familiar chart abbreviations while preserving values and units."""
    items = []
    for item in payload.split("; "):
        if item.startswith("Systolic blood pressure "):
            item = "SBP " + item.removeprefix("Systolic blood pressure ")
        elif item.startswith("Hemoglobin A1c "):
            item = "HbA1c " + item.removeprefix("Hemoglobin A1c ").replace(" %", "%")
        items.append(item)
    return "; ".join(items)


def context(parts: dict, reason: str | None) -> tuple[str, list[str]]:
    entry = parts["encounter"]
    if entry[0] == "inpatient":
        _, admitted, discharged, description, refs = entry
        sentence = (f"Admitted {admitted}; discharged {discharged}. "
                    f"Admission entry: {description}.")
    else:
        _, encounter_class, description, refs = entry
        sentence = f"{encounter_class.capitalize()} visit entered as {description}."
    if reason:
        sentence += f" Recorded reason: {reason}."
    return sentence, refs


def prior_excerpt(prior: dict | None, current: dict) -> tuple[str, list[str]] | None:
    if (not prior or "measurements" not in current or
            prior["measurements"][0] == current["measurements"][0]):
        return None
    prior_date = prior["header"][3]
    return (f"Earlier chart excerpt ({prior_date}): {measurements(prior['measurements'][0])}.",
            prior["measurements"][1])


def clinical(parts: dict, kind: str, style: str, reason: str | None,
             prior: dict | None) -> Note:
    patient, age, sex, day, header_refs = parts["header"]
    n = Note()
    title = {"progress": "PROGRESS NOTE", "narrative": "CLINICAL NOTE",
             "brief": "VISIT NOTE", "discharge": "DISCHARGE RECORD EXCERPT",
             "discharge_narrative": "HOSPITAL DISCHARGE EXCERPT"}[style]
    n.add(title)
    header = (f"{day} | Patient ID {patient} | {age} y/o {sex}" if style in ("progress", "brief", "discharge")
              else f"Patient {patient}: {age}-year-old {sex}, encounter dated {day}.")
    ctx, ctx_refs = context(parts, reason)
    past = prior_excerpt(prior, parts)

    if style in ("progress", "discharge"):
        n.add(header, header_refs)
        n.add(("Visit context\n" if kind == "visit_note" else "Admission / discharge\n") + ctx, ctx_refs)
        if "conditions" in parts:
            value, refs = parts["conditions"]
            n.add("Charted conditions\n" + value + ".", refs)
        if "measurements" in parts:
            value, refs = parts["measurements"]
            n.add("Objective data\n" + measurements(value) + ".", refs)
        if past:
            n.add("Prior recorded data\n" + past[0], past[1])
        if "medications" in parts:
            value, refs = parts["medications"]
            n.add("Medication orders\n" + value + ".", refs)
        if "procedures" in parts:
            value, refs = parts["procedures"]
            n.add("Recorded procedures\n" + value + ".", refs)
    elif style in ("narrative", "discharge_narrative"):
        first = [(header, header_refs), (ctx, ctx_refs)]
        if "conditions" in parts:
            value, refs = parts["conditions"]
            first.append(("Conditions appearing in the chart include " + natural_list(value) + ".", refs))
        n.add_joined(first)
        second = []
        if "measurements" in parts:
            value, refs = parts["measurements"]
            second.append(("Documented measurements: " + measurements(value) + ".", refs))
        if past:
            second.append(past)
        if "medications" in parts:
            value, refs = parts["medications"]
            second.append(("A medication order was recorded for " + natural_list(value) + ".", refs))
        if "procedures" in parts:
            value, refs = parts["procedures"]
            second.append(("The procedure log includes " + natural_list(value) + ".", refs))
        if second:
            n.add_joined(second)
    else:
        n.add(header, header_refs)
        n.add("Visit: " + ctx, ctx_refs)
        if "conditions" in parts:
            value, refs = parts["conditions"]
            n.add("Hx on chart: " + value + ".", refs)
        if "measurements" in parts:
            value, refs = parts["measurements"]
            n.add("Vitals/labs: " + measurements(value) + ".", refs)
        if past:
            n.add(past[0], past[1])
        if "medications" in parts:
            value, refs = parts["medications"]
            n.add("Medication order(s): " + value + ".", refs)
        if "procedures" in parts:
            value, refs = parts["procedures"]
            n.add("Procedure log: " + value + ".", refs)
    return n


def registration(parts: dict) -> Note:
    patient, _age, _sex, day, header_refs = parts["header"]
    value, insurance_refs = parts["insurance"]
    n = Note()
    n.add("REGISTRATION ENTRY")
    n.add(f"Patient ID {patient} | Encounter date {day}", header_refs)
    n.add(f"Primary insurance response recorded at registration: {value}.", insurance_refs)
    return n


def build(source_dir: Path, db_path: Path, outdir: Path) -> dict:
    if outdir.exists() and any(outdir.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {outdir}")
    source = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    source_refs = json.loads((source_dir / "provenance.json").read_text(encoding="utf-8"))
    if source["version"] != "p1-text-dev-v1" or source["patient_count"] != 20:
        raise ValueError("Expected frozen P1 text development set")
    if source["source_db_sha256"] != sha(db_path):
        raise ValueError("Visible EHR hash differs from the frozen P1 source")
    outdir.mkdir(parents=True, exist_ok=True)
    groups: dict[str, list[dict]] = defaultdict(list)
    for item in source["notes"]:
        groups[item["patient_id"]].append(item)
    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    notes = []
    provenance = {}
    counts = Counter()
    styles = Counter()
    try:
        for patient, entries in sorted(groups.items()):
            previous = None
            for index, item in enumerate(sorted(entries, key=lambda x: (x["date"], x["note_id"]))):
                base_path = source_dir / item["path"]
                if sha(base_path) != item["sha256"]:
                    raise ValueError(f"Source note hash mismatch: {base_path}")
                parts = parse(base_path.read_text(encoding="utf-8"), source_refs[item["note_id"]]["spans"])
                row = db.execute("SELECT patient_id, reason_description FROM encounters WHERE encounter_id=?",
                                 (item["encounter_id"],)).fetchone()
                if row is None or row["patient_id"] != patient:
                    raise ValueError(f"Encounter mismatch: {item['note_id']}")
                reason = cleaned(row["reason_description"]) if row["reason_description"] else None
                if item["kind"] == "discharge_summary":
                    style = ("discharge", "discharge_narrative")[index % 2]
                else:
                    style = ("progress", "narrative", "brief")[index % 3]
                rendered = clinical(parts, item["kind"], style, reason, previous)
                relative = Path(item["path"])
                dest = outdir / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(rendered.text.rstrip() + "\n", encoding="utf-8")
                notes.append({**item, "sha256": sha(dest), "style_id": style,
                              "source_note_sha256": item["sha256"]})
                provenance[item["note_id"]] = {"path": relative.as_posix(), "spans": rendered.spans}
                counts[item["kind"]] += 1
                styles[style] += 1
                if "insurance" in parts:
                    admin = registration(parts)
                    rel = Path("registration") / patient / f"{index+1:02d}_{item['date']}_registration.txt"
                    admin_dest = outdir / rel
                    admin_dest.parent.mkdir(parents=True, exist_ok=True)
                    admin_dest.write_text(admin.text.rstrip() + "\n", encoding="utf-8")
                    admin_id = item["note_id"] + ":registration"
                    notes.append({"note_id": admin_id, "patient_id": patient,
                                  "encounter_id": item["encounter_id"], "date": item["date"],
                                  "kind": "registration", "path": rel.as_posix(),
                                  "sha256": sha(admin_dest), "style_id": "registration",
                                  "source_note_id": item["note_id"]})
                    provenance[admin_id] = {"path": rel.as_posix(), "spans": admin.spans}
                    counts["registration"] += 1
                    styles["registration"] += 1
                previous = parts if "measurements" in parts else previous
    finally:
        db.close()
    manifest = {"version": "p1-clinical-text-dev-v1", "source": "Visible P1 Synthea EHR and frozen P1 text notes",
                "source_db_sha256": source["source_db_sha256"], "source_note_manifest_sha256": sha(source_dir / "manifest.json"),
                "cohort_sha256": source["cohort_sha256"], "as_of": source["as_of"], "split": "development",
                "patient_count": 20, "note_count": len(notes), "by_kind": dict(sorted(counts.items())),
                "style_counts": dict(sorted(styles.items())), "notes": notes}
    (outdir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (outdir / "provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"patients": 20, "notes": len(notes), "by_kind": manifest["by_kind"], "styles": manifest["style_counts"]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, default=Path("data/p1_text_dev"))
    ap.add_argument("--db", type=Path, default=Path("data/p1/ehr.sqlite"))
    ap.add_argument("--outdir", type=Path, default=Path("data/p1_clinical_text_dev"))
    args = ap.parse_args()
    print(json.dumps(build(args.source_dir, args.db, args.outdir), ensure_ascii=False, indent=2))
