"""Import Synthea CSV into the repository's v0.1 SQLite schema.

Source observations without LOINC codes are excluded and counted in the report.
This script does not create eligibility labels or hide records.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

TABLES = (
    "patients", "encounters", "conditions", "medications", "procedures",
    "observations", "immunizations",
)
LOINC = re.compile(r"^[0-9]+-[0-9]+$")


def rows(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        yield from csv.DictReader(stream)


def nullable(value):
    return value if value != "" else None


def timestamp(value):
    if not value:
        return None
    if len(value) == 10:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp lacks timezone: {value}")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def date(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()


def numeric(value, kind):
    if kind != "numeric" or not value:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"Numeric observation has invalid value: {value!r}") from exc


def build(csv_dir: Path, schema: Path, output: Path, report: Path):
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite {output}")
    if not all((csv_dir / f"{name}.csv").is_file() for name in TABLES):
        raise FileNotFoundError("Expected all eight source CSV files")
    output.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(output)
    counts = Counter()
    untyped_observation_codes = Counter()
    terminology = {}
    terminology_conflicts = Counter()

    def add_term(code, description, system):
        if code and description:
            key = (str(code), system)
            old = terminology.setdefault(key, description)
            if old != description:
                terminology_conflicts[f"{system}:{code}"] += 1

    def insert(table, columns, values):
        marks = ",".join("?" for _ in columns)
        conn.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({marks})", values)
        counts[table] += 1

    try:
        conn.executescript(schema.read_text(encoding="utf-8"))
        conn.execute("BEGIN")
        for r in rows(csv_dir / "patients.csv"):
            insert("patients", ("patient_id", "birthdate", "deathdate", "gender", "race", "ethnicity", "marital_status"),
                   (r["Id"], date(r["BIRTHDATE"]), date(r["DEATHDATE"]), nullable(r["GENDER"]), nullable(r["RACE"]), nullable(r["ETHNICITY"]), nullable(r["MARITAL"])))
        for r in rows(csv_dir / "encounters.csv"):
            insert("encounters", ("encounter_id", "patient_id", "start", "stop", "encounter_class", "code", "description", "reason_code", "reason_description"),
                   (r["Id"], r["PATIENT"], timestamp(r["START"]), timestamp(r["STOP"]), nullable(r["ENCOUNTERCLASS"]), nullable(r["CODE"]), nullable(r["DESCRIPTION"]), nullable(r["REASONCODE"]), nullable(r["REASONDESCRIPTION"])))
            add_term(r["CODE"], r["DESCRIPTION"], "SNOMED-CT")
        for table, pk in (("conditions", "condition_id"), ("medications", "medication_id"), ("procedures", "procedure_id")):
            for n, r in enumerate(rows(csv_dir / f"{table}.csv"), 1):
                if table != "medications" and r["SYSTEM"] != "SNOMED-CT":
                    raise ValueError(f"Unexpected {table} code system: {r['SYSTEM']}")
                base = (n, r["PATIENT"], nullable(r["ENCOUNTER"]), timestamp(r["START"]), timestamp(r["STOP"]), r["CODE"], r["DESCRIPTION"])
                cols = (pk, "patient_id", "encounter_id", "start", "stop", "code", "description")
                if table == "medications":
                    cols += ("reason_code", "reason_description")
                    base += (nullable(r["REASONCODE"]), nullable(r["REASONDESCRIPTION"]))
                insert(table, cols, base)
                add_term(r["CODE"], r["DESCRIPTION"], "RxNorm" if table == "medications" else "SNOMED-CT")
        for n, r in enumerate(rows(csv_dir / "observations.csv"), 1):
            if not LOINC.fullmatch(r["CODE"]):
                untyped_observation_codes[r["CODE"]] += 1
                continue
            kind = r["TYPE"]
            if kind not in ("numeric", "text"):
                raise ValueError(f"Unexpected observation type: {kind}")
            insert("observations", ("observation_id", "patient_id", "encounter_id", "date", "category", "code", "description", "value", "value_numeric", "units", "value_type"),
                   (n, r["PATIENT"], nullable(r["ENCOUNTER"]), date(r["DATE"]), nullable(r["CATEGORY"]), r["CODE"], r["DESCRIPTION"], nullable(r["VALUE"]), numeric(r["VALUE"], kind), nullable(r["UNITS"]), kind))
            add_term(r["CODE"], r["DESCRIPTION"], "LOINC")
        for n, r in enumerate(rows(csv_dir / "immunizations.csv"), 1):
            insert("immunizations", ("immunization_id", "patient_id", "encounter_id", "date", "code", "description"),
                   (n, r["PATIENT"], nullable(r["ENCOUNTER"]), date(r["DATE"]), nullable(r["CODE"]), nullable(r["DESCRIPTION"])))
            add_term(r["CODE"], r["DESCRIPTION"], "CVX")
        for (code, system), description in sorted(terminology.items()):
            insert("terminology", ("code", "description", "code_system"), (code, description, system))
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise ValueError(f"Foreign key failures: {violations[:5]}")
        for table in TABLES:
            source_count = sum(1 for _ in rows(csv_dir / f"{table}.csv"))
            expected = source_count - sum(untyped_observation_codes.values()) if table == "observations" else source_count
            if expected != counts[table]:
                raise ValueError(f"Row count mismatch for {table}")
        conn.commit()
        result = {"source": str(csv_dir), "database": str(output), "row_counts": dict(counts),
                  "excluded_non_loinc_observation_codes": dict(sorted(untyped_observation_codes.items())),
                  "terminology_description_conflicts": dict(sorted(terminology_conflicts.items())),
                  "foreign_key_failures": 0, "status": "p0_import_unlabeled"}
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return result
    except Exception:
        conn.rollback()
        conn.close()
        output.unlink(missing_ok=True)
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv-dir", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.csv_dir, args.schema, args.output, args.report), indent=2, ensure_ascii=False))
