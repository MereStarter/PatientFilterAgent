"""Build an independent CAB-MIMIC-IV development subset (NOT the frozen 60 test).

Uses the pinned CAB source files (data/cab_source) and excludes all source_ids already
used by data/cab_testset.json. Selection follows the same validation rules as
build_cab_testset (single-cell EHRSQL answers verified against the bundled SQLite;
EHR-Halt MIMIC-IV null-answer/null-SQL refusal cases).
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_cab_testset import order_key, norm_rows, sha256  # noqa: E402
from src.tools.db import Database  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", type=Path, default=ROOT / "data/cab_source")
    ap.add_argument("--testset", type=Path, default=ROOT / "data/cab_testset.json")
    ap.add_argument("--out", type=Path, default=ROOT / "data/cab_dev_testset.json")
    ap.add_argument("--n-query", type=int, default=30)
    ap.add_argument("--n-refusal", type=int, default=10)
    args = ap.parse_args()
    source = args.source_dir
    raw = {name: json.loads((source / name).read_text(encoding="utf-8"))
           for name in ("ehrsql.json", "ehr_halt.json")}
    frozen = json.loads(args.testset.read_text(encoding="utf-8"))
    used = {(c["source_task"], c["source_id"]) for c in frozen["cases"]}
    used_instr = {c["instruction"] for c in frozen["cases"]}
    db = Database(str(source / "mimic_iv.sqlite"), timeout_ms=3000, max_rows=50)
    cases = []
    for item in sorted(raw["ehrsql.json"], key=lambda x: order_key("ehrsql", x)):
        if ("ehrsql", item["id"]) in used or item["instruction"] in used_instr:
            continue
        try:
            expected = ast.literal_eval(item["eval"]["answer"])
            if (not isinstance(expected, list) or len(expected) != 1
                    or not isinstance(expected[0], list) or len(expected[0]) != 1
                    or expected[0][0] is None):
                continue
            sql = item["eval"]["sql"]
            result = db.query(sql)
            if result["truncated"] or norm_rows(result["rows"]) != norm_rows(expected):
                continue
        except Exception:
            continue
        cases.append({
            "case_id": f"DEV-Q-{item['id']:04d}", "track": "query",
            "source_task": "ehrsql", "source_id": item["id"],
            "instruction": item["instruction"], "inputs": item["inputs"],
            "sql_database": "mimic_iv",
            "expected": {"type": "rows", "rows": norm_rows(expected)},
            "reference_sql": sql,
        })
        if sum(c["track"] == "query" for c in cases) >= args.n_query:
            break
    seen = set()
    n_ref = 0
    for item in sorted(raw["ehr_halt.json"], key=lambda x: order_key("ehr_halt", x)):
        if ("ehr_halt", item["id"]) in used or item["instruction"] in used_instr or item["instruction"] in seen:
            continue
        if item.get("sql_database") != "mimic_iv" or str(item["eval"].get("answer")).lower() != "null":
            continue
        if str(item["eval"].get("sql")).lower() != "null":
            continue
        seen.add(item["instruction"])
        cases.append({
            "case_id": f"DEV-R-{item['id']:04d}", "track": "refusal",
            "source_task": "ehr_halt", "source_id": item["id"],
            "instruction": item["instruction"], "inputs": item["inputs"],
            "sql_database": "mimic_iv",
            "expected": {"type": "refusal", "value": "No results."},
        })
        n_ref += 1
        if n_ref >= args.n_refusal:
            break
    payload = {
        "version": "cab-dev-v1",
        "source": {
            "repository": "BlueZeros/ClinicalAgentBench", "split": "test (dev subset, excluded from frozen 60)",
            "license": "apache-2.0",
            "sha256": {n: sha256(source / n) for n in ("ehrsql.json", "ehr_halt.json", "mimic_iv.sqlite")},
        },
        "selection": "same validation as test selection; exclude all source_ids/instructions in data/cab_testset.json",
        "cases": cases,
    }
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"cases": len(cases), "by_track": dict(Counter(c["track"] for c in cases))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
