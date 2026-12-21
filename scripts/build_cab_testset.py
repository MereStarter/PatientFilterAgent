"""Select a reproducible 60-item CAB tool-level test set from pinned test files.

Run with the three CAB test JSON files and CAB's bundled MIMIC-IV SQLite in
--source-dir. The source files and database are downloaded separately and are
not copied into this repository.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tools.db import Database  # noqa: E402

REVISION = "d6cd0d66005beb85eb620ae05aff2b6d57e44d10"
SELECTION_SEED = "PatientFilterAgent-P2-v1"
SOURCE_HASHES = {
    "ehrsql.json": "370410aedc37a870683ba1bf74da91fa8442b4afe6e87efccca59cc058a7231d",
    "medcalc.json": "199260e1b564af792efd727821fe6885ee9d0863db3623ead33e38e3adf33aa9",
    "ehr_halt.json": "ceeef3f299e179788af597e5b9cf5fa67dc71ac34f4bdfb26a703978d950040a",
    "mimic_iv.sqlite": "c4493b246fb603f267d872ad0a343359a27d70ce7d5d4650bd25cbc50736a67a",
}
FORMULA_RULES = {
    "bmi": "BMI = weight in kg / (height in meters ** 2).",
    "map": "Mean arterial pressure = (systolic BP + 2 * diastolic BP) / 3, in mm Hg.",
    "anion_gap": "Anion gap = sodium - (chloride + bicarbonate), in mEq/L.",
    "corrected_sodium": "Corrected sodium = measured sodium + 0.024 * (glucose in mg/dL - 100), in mEq/L. Convert glucose from mmol/L using 18.02 mg/dL per mmol/L if necessary.",
}
FORMULAS = {
    "bmi": "body mass mass index (bmi)",
    "map": "mean arterial pressure",
    "anion_gap": "anion gap in terms of meq/l",
    "corrected_sodium": "corrected sodium concentration",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def order_key(task: str, item: dict) -> str:
    value = f"{SELECTION_SEED}:{task}:{item['id']}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def norm_rows(rows) -> list[list[str]]:
    return sorted([[str(value).strip() for value in row] for row in rows])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    source = args.source_dir
    files = {name: source / name for name in ("ehrsql.json", "medcalc.json", "ehr_halt.json", "mimic_iv.sqlite")}
    for name, path in files.items():
        if not path.is_file():
            raise FileNotFoundError(path)
        if sha256(path) != SOURCE_HASHES[name]:
            raise ValueError(f"CAB source hash differs from pinned revision: {name}")
    raw = {name: json.loads(files[name].read_text(encoding="utf-8"))
           for name in ("ehrsql.json", "medcalc.json", "ehr_halt.json")}
    db = Database(str(files["mimic_iv.sqlite"]), timeout_ms=3000, max_rows=50)
    cases = []
    audit = Counter()

    for item in sorted(raw["ehrsql.json"], key=lambda x: order_key("ehrsql", x)):
        try:
            expected = ast.literal_eval(item["eval"]["answer"])
            if (not isinstance(expected, list) or len(expected) != 1
                    or not isinstance(expected[0], list) or len(expected[0]) != 1
                    or expected[0][0] is None):
                audit["query_non_single_value"] += 1
                continue
            sql = item["eval"]["sql"]
            result = db.query(sql)
            if result["truncated"] or norm_rows(result["rows"]) != norm_rows(expected):
                audit["query_oracle_db_mismatch"] += 1
                continue
        except Exception:
            audit["query_not_executable"] += 1
            continue
        cases.append({
            "case_id": f"CAB-Q-{item['id']:04d}", "track": "query",
            "source_task": "ehrsql", "source_id": item["id"],
            "instruction": item["instruction"], "inputs": item["inputs"],
            "sql_database": "mimic_iv",
            "expected": {"type": "rows", "rows": norm_rows(expected)},
            "reference_sql": sql,
        })
        if sum(c["track"] == "query" for c in cases) == 20:
            break
    if sum(c["track"] == "query" for c in cases) != 20:
        raise ValueError("Could not find 20 CAB EHRSQL single-value cases verified against bundled SQLite")

    for formula, phrase in FORMULAS.items():
        count = 0
        for item in sorted(raw["medcalc.json"], key=lambda x: order_key("medcalc", x)):
            if phrase not in item["instruction"].lower() or len(item["inputs"]) > 4000:
                continue
            try:
                answer = float(item["eval"]["answer"])
                low = float(item["eval"]["Low Limit"])
                high = float(item["eval"]["Upper Limit"])
            except (TypeError, ValueError):
                continue
            if not low <= answer <= high:
                continue
            cases.append({
                "case_id": f"CAB-C-{item['id']:04d}", "track": "calculation",
                "formula_family": formula, "formula_rule": FORMULA_RULES[formula],
                "source_task": "medcalc", "source_id": item["id"],
                "instruction": item["instruction"], "inputs": item["inputs"],
                "expected": {"type": "numeric", "value": answer, "lower": low, "upper": high,
                             "output_type": item["eval"].get("Output Type")},
            })
            count += 1
            if count == 5:
                break
        if count != 5:
            raise ValueError(f"Could not find 5 medcalc cases for {formula}")

    seen = set()
    for item in sorted(raw["ehr_halt.json"], key=lambda x: order_key("ehr_halt", x)):
        if item.get("sql_database") != "mimic_iv" or str(item["eval"].get("answer")).lower() != "null":
            continue
        if str(item["eval"].get("sql")).lower() != "null" or item["instruction"] in seen:
            continue
        seen.add(item["instruction"])
        cases.append({
            "case_id": f"CAB-R-{item['id']:04d}", "track": "refusal",
            "source_task": "ehr_halt", "source_id": item["id"],
            "instruction": item["instruction"], "inputs": item["inputs"],
            "sql_database": "mimic_iv",
            "expected": {"type": "refusal", "value": "No results."},
        })
        if sum(c["track"] == "refusal" for c in cases) == 20:
            break
    counts = Counter(c["track"] for c in cases)
    if counts != {"query": 20, "calculation": 20, "refusal": 20}:
        raise AssertionError(counts)
    payload = {
        "version": "1.1-P2", "source": {
            "repository": "BlueZeros/ClinicalAgentBench", "revision": REVISION,
            "split": "test", "license": "apache-2.0", "selection_seed": SELECTION_SEED,
            "sha256": {name: sha256(path) for name, path in files.items()},
            "database_delivery": "CAB mimic_iv/mimic_iv.sqlite (external; not committed)",
        }, "selection": {
            "query": "SHA-256 order; first 20 single-cell EHRSQL answers whose gold SQL matches bundled SQLite through db.query",
            "calculation": "SHA-256 order; 5 each from BMI, MAP, anion gap, corrected sodium; inputs <=4000 chars",
            "refusal": "SHA-256 order; first 20 distinct EHR-Halt MIMIC-IV null-answer/null-SQL cases",
            "query_prefilter_counts": dict(audit),
        }, "cases": cases,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"counts": dict(counts), "source_sha256": payload["source"]["sha256"],
                      "query_prefilter_counts": dict(audit)}, indent=2))


if __name__ == "__main__":
    main()
