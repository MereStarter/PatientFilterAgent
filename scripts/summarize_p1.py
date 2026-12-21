"""Merge held-out P1 outputs and evaluate all three arms with the project harness."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.eval.harness import evaluate  # noqa: E402


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--split", choices=("development", "test"), default="test")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    cohort = json.loads((ROOT / "data/p1/cohort.json").read_text(encoding="utf-8"))
    patient_ids = set(cohort[args.split])
    truth = json.loads((ROOT / "data/p1/ground_truth.json").read_text(encoding="utf-8"))
    truth["records"] = [r for r in truth["records"] if r["patient_id"] in patient_ids]
    expected_keys = {(r["patient_id"], r["protocol_id"]) for r in truth["records"]}
    subset_truth = args.out / f"p1_{args.split}_truth.json"
    subset_truth.write_text(json.dumps(truth, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    names = ("healthy", "obesity", "htn", "ibt")
    all_rows = []
    arm_rows = {}
    for arm in ("S", "C", "D"):
        if arm == "S":
            rows = read_jsonl(ROOT / "results" / f"p1_S_{args.split}.jsonl")
        else:
            parts = [args.work / f"p1_{name}_{arm}_{args.split}.jsonl" for name in names]
            rows = ([r for path in parts for r in read_jsonl(path)] if all(p.is_file() for p in parts)
                    else read_jsonl(args.work / f"p1_{arm}_{args.split}.jsonl"))
        keys = [(r["patient_id"], r["protocol_id"]) for r in rows]
        if len(keys) != len(set(keys)) or set(keys) != expected_keys:
            raise ValueError(f"{arm} output has missing, extra or duplicate cases")
        if any(r["arm"] != arm for r in rows):
            raise ValueError(f"Wrong arm marker in {arm} output")
        rows.sort(key=lambda r: (r["patient_id"], r["protocol_id"]))
        arm_rows[arm] = rows
        all_rows.extend(rows)
        (args.out / f"p1_{arm}_{args.split}.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
    combined = args.out / f"p1_SCD_{args.split}.jsonl"
    combined.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_rows), encoding="utf-8")
    metrics = evaluate(subset_truth, combined, args.out / f"results_p1_SCD_{args.split}.csv")
    oracle = {(r["patient_id"], r["protocol_id"]): r for r in truth["records"]}
    detail = {}
    for arm, rows in arm_rows.items():
        criterion_errors = sum(
            c["status"] != oracle[r["patient_id"], r["protocol_id"]]["criteria"][c["criterion_id"]]
            for r in rows for c in r["criteria"]
        )
        nonexhaustive = sum(not c["coverage"]["exhaustive"] for r in rows for c in r["criteria"])
        usage = Counter()
        for r in rows:
            trace = r.get("trace", {})
            usage["calls"] += trace.get("model_calls", 0)
            usage["prompt_tokens"] += trace.get("token_usage", {}).get("prompt", 0)
            usage["completion_tokens"] += trace.get("token_usage", {}).get("completion", 0)
            usage["case_seconds"] += trace.get("seconds", 0)
        detail[arm] = {
            "decisions": dict(Counter(r["decision"] for r in rows)),
            "criterion_status_errors": criterion_errors,
            "nonexhaustive_criteria": nonexhaustive,
            "usage": dict(usage),
        }
    c = {(r["patient_id"], r["protocol_id"]): r for r in arm_rows["C"]}
    d = {(r["patient_id"], r["protocol_id"]): r for r in arm_rows["D"]}
    paired = sum(c[k]["decision"] != d[k]["decision"] for k in expected_keys)
    report = {"split": args.split, "n_cases_per_arm": len(expected_keys), "metrics": metrics,
              "detail": detail, "C_D_decision_disagreements": paired}
    path = args.out / f"summary_p1_SCD_{args.split}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
