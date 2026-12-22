"""Render every visible P1 development EHR event as source-grounded text."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

AS_OF = "2026-12-15"
CUTOFF = "2026-12-16"
SPECS = {
    "conditions": ("condition_id", "start"),
    "medications": ("medication_id", "start"),
    "procedures": ("procedure_id", "start"),
    "observations": ("observation_id", "date"),
    "immunizations": ("immunization_id", "date"),
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def value(item: object) -> str:
    if item is None or str(item) == "":
        return "not recorded"
    return " ".join(str(item).split())


def ref(table: str, key: str, row: sqlite3.Row) -> str:
    return f"{table}.{key}={row[key]}"


class Document:
    def __init__(self) -> None:
        self.text = ""
        self.spans: list[dict] = []

    def add(self, sentence: str, rows: list[str] | tuple[str, ...] = ()) -> None:
        start = len(self.text)
        self.text += sentence.rstrip() + "\n\n"
        if rows:
            self.spans.append({"start": start, "end": start + len(sentence.rstrip()),
                               "source_rows": list(rows)})


def patient_header(doc: Document, person: sqlite3.Row, encounter: sqlite3.Row) -> None:
    born = date.fromisoformat(person["birthdate"])
    visited = date.fromisoformat(encounter["start"][:10])
    age = visited.year - born.year - ((visited.month, visited.day) < (born.month, born.day))
    doc.add(f"Patient {person['patient_id']}. Date of birth: {person['birthdate']}. "
            f"Age at encounter: {age} y/o. "
            f"Sex: {value(person['gender'])}. Race: {value(person['race'])}. "
            f"Ethnicity: {value(person['ethnicity'])}. Marital status: {value(person['marital_status'])}.",
            [ref("patients", "patient_id", person), ref("encounters", "encounter_id", encounter)])
    event = (f"Encounter {encounter['encounter_id']} began {encounter['start']}; "
             f"class: {value(encounter['encounter_class'])}; "
             f"recorded as {value(encounter['description'])} "
             f"(SNOMED code {value(encounter['code'])}).")
    doc.add(event, [ref("encounters", "encounter_id", encounter)])
    if encounter["stop"] and encounter["stop"][:10] <= AS_OF:
        doc.add(f"Encounter ended {encounter['stop']}.", [ref("encounters", "encounter_id", encounter)])
    if encounter["reason_code"] or encounter["reason_description"]:
        doc.add(f"Recorded reason: {value(encounter['reason_description'])} "
                f"(code {value(encounter['reason_code'])}).",
                [ref("encounters", "encounter_id", encounter)])


def fact_sentence(table: str, row: sqlite3.Row) -> str:
    if table == "conditions":
        end = row["stop"] if row["stop"] and row["stop"][:10] <= AS_OF else "no end recorded by assessment date"
        return (f"Diagnosis entry {row['condition_id']}: {value(row['description'])} "
                f"(SNOMED {value(row['code'])}); onset {row['start']}; {end}.")
    if table == "medications":
        end = row["stop"] if row["stop"] and row["stop"][:10] <= AS_OF else "no end recorded by assessment date"
        reason = (f"; reason {value(row['reason_description'])} (code {value(row['reason_code'])})"
                  if row["reason_code"] or row["reason_description"] else "")
        return (f"Medication order {row['medication_id']}: {value(row['description'])} "
                f"(RxNorm {value(row['code'])}); started {row['start']}; {end}{reason}.")
    if table == "procedures":
        end = f"; ended {row['stop']}" if row["stop"] and row["stop"][:10] <= AS_OF else ""
        return (f"Procedure entry {row['procedure_id']}: {value(row['description'])} "
                f"(SNOMED {value(row['code'])}); began {row['start']}{end}.")
    if table == "observations":
        unit = f" {row['units']}" if row["units"] else ""
        category = f"; category {value(row['category'])}" if row["category"] else ""
        numeric = (f"; parsed numeric {row['value_numeric']}" if row["value_numeric"] is not None
                   and row["value_type"] == "numeric" else "")
        return (f"Observation entry {row['observation_id']} on {row['date']}: "
                f"{value(row['description'])} (LOINC {value(row['code'])}) = "
                f"{value(row['value'])}{unit}; type {value(row['value_type'])}{numeric}{category}.")
    if table == "immunizations":
        return (f"Immunization entry {row['immunization_id']} on {row['date']}: "
                f"{value(row['description'])} (CVX {value(row['code'])}).")
    raise ValueError(table)


def add_facts(doc: Document, grouped: dict[str, list[sqlite3.Row]]) -> Counter:
    counts = Counter()
    headings = {"conditions": "Recorded diagnoses", "medications": "Medication orders",
                "procedures": "Procedures", "observations": "Observations and measurements",
                "immunizations": "Immunizations"}
    for table in SPECS:
        rows = grouped.get(table, [])
        if not rows:
            continue
        doc.add(headings[table])
        for row in rows:
            doc.add(fact_sentence(table, row), [ref(table, SPECS[table][0], row)])
            counts[table] += 1
    return counts


def add_output(root: Path, manifest: list[dict], provenance: dict, counts: Counter,
               patient: str, encounter: sqlite3.Row, kind: str, doc: Document,
               index: int, suffix: str) -> None:
    relative = Path(kind) / patient / f"{index:03d}_{encounter['start'][:10]}_{suffix}.txt"
    destination = root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(doc.text.rstrip() + "\n", encoding="utf-8")
    note_id = f"{patient}:{encounter['encounter_id']}:{suffix}"
    manifest.append({"note_id": note_id, "patient_id": patient,
                     "encounter_id": encounter["encounter_id"],
                     "kind": suffix, "date": encounter["start"][:10],
                     "path": relative.as_posix(), "sha256": sha(destination)})
    provenance[note_id] = {"path": relative.as_posix(), "spans": doc.spans}
    counts[suffix] += 1


def build(db_path: Path, cohort_path: Path, outdir: Path, split: str = "test") -> dict:
    if outdir.exists() and any(outdir.iterdir()):
        raise FileExistsError(outdir)
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    if split not in ("development", "test"):
        raise ValueError(split)
    patients = cohort[split]
    assert len(patients) == (106 if split == "test" else 20)
    outdir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    manifest: list[dict] = []
    provenance: dict = {}
    document_counts = Counter()
    row_counts = Counter()
    try:
        for patient in sorted(patients):
            person = db.execute("SELECT * FROM patients WHERE patient_id=?", (patient,)).fetchone()
            if not person:
                raise ValueError(f"Missing patient {patient}")
            encounters = db.execute(
                "SELECT * FROM encounters WHERE patient_id=? AND start<? ORDER BY start,encounter_id",
                (patient, CUTOFF),
            ).fetchall()
            encounter_ids = {row["encounter_id"] for row in encounters}
            facts = defaultdict(lambda: defaultdict(list))
            for table, (key, day_column) in SPECS.items():
                rows = db.execute(
                    f"SELECT * FROM {table} WHERE patient_id=? AND {day_column}<? "
                    f"ORDER BY {day_column},{key}", (patient, CUTOFF)
                ).fetchall()
                for row in rows:
                    if row["encounter_id"] not in encounter_ids:
                        raise ValueError(f"Unlinked in-window row: {table}.{key}={row[key]}")
                    facts[row["encounter_id"]][table].append(row)
            for index, encounter in enumerate(encounters, 1):
                encounter_facts = facts[encounter["encounter_id"]]
                clinical = Document()
                clinical.add("ENCOUNTER RECORD")
                patient_header(clinical, person, encounter)
                clinical_rows = {name: rows for name, rows in encounter_facts.items()}
                insurance = [r for r in clinical_rows.get("observations", []) if r["code"] == "76437-3"]
                clinical_rows["observations"] = [r for r in clinical_rows.get("observations", []) if r["code"] != "76437-3"]
                row_counts.update(add_facts(clinical, clinical_rows))
                add_output(outdir, manifest, provenance, document_counts, patient,
                           encounter, "notes", clinical, index, "visit_record")
                if insurance:
                    admin = Document()
                    admin.add("REGISTRATION RECORD")
                    patient_header(admin, person, encounter)
                    row_counts.update(add_facts(admin, {"observations": insurance}))
                    add_output(outdir, manifest, provenance, document_counts, patient,
                               encounter, "registration", admin, index, "registration")
    finally:
        db.close()
    metadata = {
        "version": "p1-text-test-complete-v1" if split == "test" else "p1-text-dev-complete-v2",
        "source": "P1 visible Synthea EHR only",
        "source_db_sha256": sha(db_path), "cohort_sha256": sha(cohort_path),
        "as_of": AS_OF, "split": split, "patient_count": len(patients),
        "document_count": len(manifest), "documents_by_kind": dict(document_counts),
        "source_rows_by_table": {"patients": len(patients), "encounters": document_counts["visit_record"],
                                 **dict(row_counts)},
        "notes": manifest,
    }
    (outdir / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    (outdir / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    return {key: metadata[key] for key in ("patient_count", "document_count", "documents_by_kind", "source_rows_by_table")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--outdir", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), default="test")
    args = parser.parse_args()
    print(json.dumps(build(args.db, args.cohort, args.outdir, args.split), indent=2))
