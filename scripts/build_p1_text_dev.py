"""Render 20 P1 development patients as source-grounded free-text notes.

Only the visible SQLite is read. The JSON manifest and provenance map are for
audit; the Agent input is the collection of .txt files under notes/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

AS_OF = "2026-12-15"
START = "2023-12-15"
TARGET = ("8480-6", "39156-5", "4548-4", "76437-3")
PK = {"encounters": "encounter_id", "conditions": "condition_id",
      "medications": "medication_id", "procedures": "procedure_id",
      "observations": "observation_id", "patients": "patient_id"}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ref(table: str, row: sqlite3.Row) -> str:
    return f"{table}.{PK[table]}={row[PK[table]]}"


def clean_desc(value: str) -> str:
    return re.sub(r"\s*\((?:procedure|finding|disorder|situation|regime/therapy|person)\)$",
                  "", value.rstrip("."), flags=re.IGNORECASE)


class Note:
    def __init__(self):
        self.text = ""
        self.spans = []

    def line(self, sentence: str, refs=()):
        sentence = sentence.rstrip()
        start = len(self.text)
        self.text += sentence + "\n\n"
        if refs:
            self.spans.append({"start": start, "end": start + len(sentence),
                               "source_rows": list(refs)})


def select_encounters(db: sqlite3.Connection, patient: str) -> list[sqlite3.Row]:
    rows = db.execute("SELECT * FROM encounters WHERE patient_id=? AND start<? ORDER BY start DESC,encounter_id DESC",
                      (patient, "2026-12-16")).fetchall()
    picked = []
    seen = set()

    def add(row):
        if row["encounter_id"] not in seen:
            seen.add(row["encounter_id"]); picked.append(row)

    # Three recent encounters carrying relevant observations when possible.
    for row in rows:
        if row["start"][:10] < START:
            continue
        has_target = db.execute("SELECT 1 FROM observations WHERE encounter_id=? AND code IN ('8480-6','39156-5','4548-4','76437-3') LIMIT 1",
                                (row["encounter_id"],)).fetchone()
        if has_target:
            add(row)
            if len(picked) >= 3:
                break
    # Include another visit for surrounding history.
    for row in rows:
        if len(picked) >= 4:
            break
        if row["encounter_class"] == "inpatient" and not inpatient_has_content(db, row["encounter_id"]):
            continue
        add(row)
    # Include one real hospitalization if available; never invent an admission.
    for row in rows:
        if row["encounter_class"] == "inpatient" and row["stop"] and inpatient_has_content(db, row["encounter_id"]):
            add(row)
            break
    return sorted(picked, key=lambda x: (x["start"], x["encounter_id"]))


def active_conditions(db, patient, day):
    rows = db.execute("SELECT * FROM conditions WHERE patient_id=? AND start<=? AND (stop IS NULL OR stop>=?) "
                      "ORDER BY start DESC,condition_id DESC", (patient, day+"T23:59:59Z", day)).fetchall()
    clinical = ("disorder", "disease", "syndrome", "hypertension", "diabetes", "obesity",
                "transplant", "asthma", "overweight", "prediabetes", "anemia")
    return [x for x in rows if any(t in x["description"].lower() for t in clinical)][:3]


def inpatient_has_content(db, encounter_id):
    procedures = {x[0] for x in db.execute("SELECT description FROM procedures WHERE encounter_id=?", (encounter_id,))}
    conditions = {x[0] for x in db.execute("SELECT description FROM conditions WHERE encounter_id=?", (encounter_id,))
                  if any(t in x[0].lower() for t in ("disorder", "disease", "syndrome", "hypertension", "diabetes", "obesity", "transplant", "asthma", "overweight", "prediabetes", "anemia"))}
    medicines = {x[0] for x in db.execute("SELECT description FROM medications WHERE encounter_id=?", (encounter_id,))}
    return bool(procedures or conditions) and len(procedures) + len(conditions) + len(medicines) >= 2


def encounter_facts(db, row):
    eid = row["encounter_id"]
    obs = db.execute("SELECT * FROM observations WHERE encounter_id=? AND date<=? "
                     "AND code IN ('8480-6','39156-5','4548-4','76437-3') "
                     "ORDER BY date DESC,observation_id DESC", (eid, AS_OF)).fetchall()
    meds = db.execute("SELECT * FROM medications WHERE encounter_id=? ORDER BY start DESC,medication_id DESC LIMIT 3", (eid,)).fetchall()
    all_procs = db.execute("SELECT * FROM procedures WHERE encounter_id=? ORDER BY start ASC,procedure_id ASC", (eid,)).fetchall()
    procs = []
    seen = set()
    for proc in all_procs:
        if proc["description"] not in seen:
            seen.add(proc["description"]); procs.append(proc)
        if len(procs) >= 3:
            break
    return obs, meds, procs


def render(db, patient, person, encounter):
    day = encounter["start"][:10]
    inpatient = (encounter["encounter_class"] == "inpatient" and encounter["stop"]
                 and inpatient_has_content(db, encounter["encounter_id"]))
    kind = "discharge_summary" if inpatient else "visit_note"
    n = Note()
    n.line("DISCHARGE SUMMARY" if inpatient else "CLINICAL VISIT NOTE")
    birthday = date.fromisoformat(person["birthdate"])
    service = date.fromisoformat(day)
    age = service.year-birthday.year-((service.month,service.day)<(birthday.month,birthday.day))
    n.line(f"Patient ID: {patient}    Age: {age}    Sex: {person['gender'] or 'not recorded'}    Date of service: {day}",
           [ref("patients", person), ref("encounters", encounter)])
    if inpatient:
        n.line(f"Admission: {day}. Discharge: {encounter['stop'][:10]}. "
               f"The admission record describes {clean_desc(encounter['description'])}.", [ref("encounters", encounter)])
    else:
        n.line(f"This {encounter['encounter_class']} visit was documented as "
               f"{clean_desc(encounter['description'])}.", [ref("encounters", encounter)])

    linked = db.execute("SELECT * FROM conditions WHERE encounter_id=? ORDER BY start,condition_id", (encounter["encounter_id"],)).fetchall()
    conditions = []
    seen_desc = set()
    candidate_conditions = list(linked) if inpatient else list(linked) + active_conditions(db, patient, day)
    for x in candidate_conditions:
        if not any(t in x["description"].lower() for t in ("disorder", "disease", "syndrome", "hypertension", "diabetes", "obesity", "transplant", "asthma", "overweight", "prediabetes", "anemia")):
            continue
        if x["description"] not in seen_desc:
            seen_desc.add(x["description"]); conditions.append(x)
        if len(conditions) >= 3:
            break
    if conditions:
        desc = "; ".join(dict.fromkeys(clean_desc(x["description"]) for x in conditions))
        n.line(f"Charted conditions at this encounter include {desc}.", [ref("conditions", x) for x in conditions])

    obs, meds, procs = encounter_facts(db, encounter)
    # Keep one entry per code per encounter. Each sentence cites its exact row.
    used = set()
    labels = {"8480-6": "Systolic blood pressure", "39156-5": "BMI",
              "4548-4": "Hemoglobin A1c", "76437-3": "Primary insurance response"}
    measurements = []
    measurement_refs = []
    for o in obs:
        code = o["code"]
        if code in used:
            continue
        used.add(code)
        value = o["value"]
        if value is None:
            continue
        if code == "76437-3":
            n.line(f"At registration, the recorded primary insurance response was '{value}'.",
                   [ref("observations", o)])
        else:
            unit = "mmHg" if code == "8480-6" else "kg/m2" if code == "39156-5" else (o["units"] or "")
            measurements.append(f"{labels[code]} {value} {unit}")
            measurement_refs.append(ref("observations", o))
    if measurements:
        n.line(f"Measurements recorded on this encounter include {'; '.join(measurements)}.", measurement_refs)

    if meds:
        names = "; ".join(dict.fromkeys(clean_desc(x["description"]) for x in meds))
        n.line(f"Medication orders associated with this encounter include {names}.", [ref("medications", x) for x in meds])
    if procs:
        names = "; ".join(dict.fromkeys(clean_desc(x["description"]) for x in procs))
        lead = "During the admission, recorded procedures include" if inpatient else "The procedure record includes"
        n.line(f"{lead} {names}. ", [ref("procedures", x) for x in procs])
    return kind, n


def build(db_path: Path, cohort_path: Path, outdir: Path):
    if outdir.exists() and any(outdir.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {outdir}")
    outdir.mkdir(parents=True, exist_ok=True)
    cohort = json.loads(cohort_path.read_text(encoding="utf-8"))
    ids = cohort["development"]
    if len(ids) != 20 or len(set(ids)) != 20:
        raise ValueError("Expected the frozen 20-patient P1 development split")
    db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    manifest = []
    provenance = {}
    counts = Counter()
    try:
        for patient in sorted(ids):
            person = db.execute("SELECT * FROM patients WHERE patient_id=?", (patient,)).fetchone()
            if person is None:
                raise ValueError(f"Patient absent: {patient}")
            encounters = select_encounters(db, patient)
            if len(encounters) < 3:
                raise ValueError(f"Fewer than three encounters: {patient}")
            for idx, encounter in enumerate(encounters, 1):
                kind, note = render(db, patient, person, encounter)
                relative = Path("notes") / patient / f"{idx:02d}_{encounter['start'][:10]}_{kind}.txt"
                destination = outdir / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(note.text.rstrip()+"\n", encoding="utf-8")
                note_id = f"{patient}:{encounter['encounter_id']}"
                manifest.append({"note_id": note_id, "patient_id": patient,
                                 "encounter_id": encounter["encounter_id"], "kind": kind,
                                 "date": encounter["start"][:10], "path": relative.as_posix(),
                                 "sha256": sha(destination)})
                provenance[note_id] = {"path": relative.as_posix(), "spans": note.spans}
                counts[kind] += 1
    finally:
        db.close()
    meta = {"version": "p1-text-dev-v1", "source": "P1 visible Synthea SQLite only",
            "source_db_sha256": sha(db_path), "cohort_sha256": sha(cohort_path),
            "as_of": AS_OF, "split": "development", "patient_count": len(ids),
            "note_count": len(manifest), "by_kind": dict(counts), "notes": manifest}
    (outdir/"manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    (outdir/"provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return {k: meta[k] for k in ("patient_count", "note_count", "by_kind", "source_db_sha256")}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, default=Path("data/p1/ehr.sqlite"))
    p.add_argument("--cohort", type=Path, default=Path("data/p1/cohort.json"))
    p.add_argument("--outdir", type=Path, default=Path("data/p1_text_dev"))
    a = p.parse_args()
    print(json.dumps(build(a.db, a.cohort, a.outdir), ensure_ascii=False, indent=2))
