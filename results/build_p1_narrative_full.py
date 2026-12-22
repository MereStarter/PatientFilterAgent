"""Render every visible P1 encounter into varied, source-grounded text.

Zero API calls. Keeps one document per encounter and registration, with every
source row linked to an exact output span. This is a reproducible text corpus,
not a claim of clinician-authored realism.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "results/text_main_ce8b789"))
import build_text_test as base

PERSONAS = ("brief", "narrative", "problem_oriented", "abbreviated")


def persona(patient_id: str) -> str:
    index = int(hashlib.sha256(patient_id.encode()).hexdigest(), 16) % len(PERSONAS)
    return PERSONAS[index]


def patient_header(doc, person, encounter) -> None:
    born = date.fromisoformat(person["birthdate"])
    visited = date.fromisoformat(encounter["start"][:10])
    age = visited.year - born.year - ((visited.month, visited.day) < (born.month, born.day))
    style = persona(person["patient_id"])
    intro = {
        "brief": f"Patient {person['patient_id']}. Date of birth: {person['birthdate']}. Age at encounter: {age} y/o. Sex: {base.value(person['gender'])}.",
        "narrative": f"Patient {person['patient_id']} was {age} years old at this visit. Date of birth: {person['birthdate']}. Age at encounter: {age} y/o. Sex: {base.value(person['gender'])}.",
        "problem_oriented": f"Patient {person['patient_id']} | Date of birth: {person['birthdate']} | Age at encounter: {age} y/o | Sex: {base.value(person['gender'])}.",
        "abbreviated": f"Pt {person['patient_id']}. Date of birth: {person['birthdate']}. Age at encounter: {age} y/o. Sex: {base.value(person['gender'])}.",
    }[style]
    doc.add(intro + f" Race: {base.value(person['race'])}; ethnicity: {base.value(person['ethnicity'])}; marital status: {base.value(person['marital_status'])}.",
            [base.ref("patients", "patient_id", person), base.ref("encounters", "encounter_id", encounter)])
    klass = base.value(encounter["encounter_class"])
    description = base.value(encounter["description"])
    opening = {
        "brief": f"{encounter['start']}: {klass} encounter, {description}.",
        "narrative": f"On {encounter['start']}, the patient had a {klass} encounter recorded as {description}.",
        "problem_oriented": f"Visit {encounter['start']} | setting: {klass} | encounter type: {description}.",
        "abbreviated": f"{encounter['start']} {klass} visit: {description}.",
    }[style]
    doc.add(opening, [base.ref("encounters", "encounter_id", encounter)])
    if encounter["stop"] and encounter["stop"][:10] <= base.AS_OF:
        doc.add(f"Visit ended {encounter['stop']}.", [base.ref("encounters", "encounter_id", encounter)])
    if encounter["reason_code"] or encounter["reason_description"]:
        doc.add(f"Reason documented: {base.value(encounter['reason_description'])}.",
                [base.ref("encounters", "encounter_id", encounter)])


def fact_sentence(table: str, row) -> str:
    style = persona(row["patient_id"])
    if table == "conditions":
        desc, started = base.value(row["description"]), row["start"]
        ending = (f" Resolution recorded {row['stop']}." if row["stop"] and row["stop"][:10] <= base.AS_OF
                  else " No resolution date documented.")
        lead = {"brief": f"Diagnosis documented {started}: {desc}.",
                "narrative": f"A diagnosis of {desc} was entered with onset {started}.",
                "problem_oriented": f"Problem: {desc}; onset {started}.",
                "abbreviated": f"Dx {desc}, onset {started}."}[style]
        return lead + ending
    if table == "medications":
        desc, started = base.value(row["description"]), row["start"]
        lead = {"brief": f"Prescription started {started}: {desc}.",
                "narrative": f"The chart records an order for {desc} beginning {started}.",
                "problem_oriented": f"Medication: {desc}; start {started}.",
                "abbreviated": f"Rx {desc}, started {started}."}[style]
        if row["stop"] and row["stop"][:10] <= base.AS_OF:
            lead += f" Stop date {row['stop']}."
        else:
            lead += " No stop date documented."
        if row["reason_description"]:
            lead += f" Indication recorded as {base.value(row['reason_description'])}."
        return lead
    if table == "procedures":
        lead = {"brief": f"Procedure {row['start']}: {base.value(row['description'])}.",
                "narrative": f"On {row['start']}, {base.value(row['description'])} was recorded.",
                "problem_oriented": f"Procedure: {base.value(row['description'])}; date {row['start']}.",
                "abbreviated": f"Proc {row['start']}: {base.value(row['description'])}."}[style]
        if row["stop"] and row["stop"][:10] <= base.AS_OF:
            lead += f" Ended {row['stop']}."
        return lead
    if table == "observations":
        unit = f" {row['units']}" if row["units"] else ""
        label = base.value(row["description"])
        result = f"{base.value(row['value'])}{unit}"
        # Lab/vital report lines are intentionally concise, as in a chart.
        return {"brief": f"{row['date']} — {label}: {result}.",
                "narrative": f"On {row['date']}, {label} was recorded as {result}.",
                "problem_oriented": f"Result | {row['date']} | {label} | {result}.",
                "abbreviated": f"{row['date']} {label}: {result}."}[style]
    if table == "immunizations":
        return f"Immunization on {row['date']}: {base.value(row['description'])}."
    raise ValueError(table)


def add_facts(doc, grouped) -> Counter:
    counts = Counter()
    headings = {"conditions": "Diagnoses", "medications": "Medication history",
                "procedures": "Procedures", "observations": "Results and vital signs",
                "immunizations": "Immunizations"}
    for table in base.SPECS:
        rows = grouped.get(table, [])
        if not rows:
            continue
        doc.add(headings[table])
        for row in rows:
            doc.add(fact_sentence(table, row), [base.ref(table, base.SPECS[table][0], row)])
            counts[table] += 1
    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--cohort", type=Path, required=True)
    ap.add_argument("--outdir", type=Path, required=True)
    ap.add_argument("--split", choices=("development", "test"), required=True)
    args = ap.parse_args()
    base.patient_header = patient_header
    base.fact_sentence = fact_sentence
    base.add_facts = add_facts
    summary = base.build(args.db, args.cohort, args.outdir, args.split)
    path = args.outdir / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["version"] = "p1-narrative-full-v1"
    manifest["rendering"] = "deterministic varied text; zero LLM calls"
    manifest["personas"] = {pid: persona(pid) for pid in json.loads(args.cohort.read_text(encoding="utf-8"))[args.split]}
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
