"""Score the frozen free-text P1 and P1-hard test sets separately."""
from __future__ import annotations

import json
import sys
import argparse
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.eval.harness import evaluate

OUT = ROOT / "results/narrative_main_70567a3"
TRUTH = ROOT / "results/p1_text_test_truth_742.json"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", type=Path, default=OUT)
    ap.add_argument("--truth", type=Path, default=TRUTH)
    ap.add_argument("--arms", nargs="+", choices=("S", "C", "D"), default=["S", "C", "D"])
    args = ap.parse_args()
    out = args.outdir
    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    rows = [json.loads(line) for arm in args.arms for line in (out / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines() if line]
    assert len(rows) == 742 * len(args.arms)
    for label, predicate in (("p1", lambda p: not p.startswith("PROTO-HARD-")),
                             ("p1_hard", lambda p: p.startswith("PROTO-HARD-"))):
        selected_truth = [r for r in truth["records"] if predicate(r["protocol_id"])]
        selected_rows = [r for r in rows if predicate(r["protocol_id"])]
        expected_n = 424 if label == "p1" else 318
        assert len(selected_truth) == expected_n and len(selected_rows) == len(args.arms) * expected_n
        truth_path = out / f"{label}_truth.json"
        rows_path = out / f"{label}_arms.jsonl"
        truth_path.write_text(json.dumps({"version": truth["version"], "records": selected_truth}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rows_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in selected_rows), encoding="utf-8")
        metrics = evaluate(truth_path, rows_path, out / f"{label}_cases.csv")
        oracle = {(r["patient_id"], r["protocol_id"]): r for r in selected_truth}
        error_details = defaultdict(list)
        for arm in args.arms:
            arm_rows = [r for r in selected_rows if r["arm"] == arm]
            criteria_total = criteria_match = 0
            errors_by_protocol = Counter()
            decision_errors_by_protocol = Counter()
            status_confusion = Counter()
            retrieval = Counter()
            for row in arm_rows:
                key = (row["patient_id"], row["protocol_id"])
                gold = oracle[key]
                expected = gold["true_decision"] if gold["evidence_sufficient"] else "pending_review"
                if row["decision"] != expected:
                    decision_errors_by_protocol[row["protocol_id"]] += 1
                    error_details[arm].append({"patient_id": row["patient_id"], "protocol_id": row["protocol_id"], "expected": expected, "decision": row["decision"]})
                for criterion in row["criteria"]:
                    criteria_total += 1
                    actual = criterion["status"]
                    wanted = gold["criteria"][criterion["criterion_id"]]
                    criteria_match += actual == wanted
                    if actual != wanted:
                        errors_by_protocol[row["protocol_id"]] += 1
                        status_confusion[f"{wanted}->{actual}"] += 1
                for k, v in row["trace"].get("retrieval", {}).items():
                    if isinstance(v, (int, float)):
                        retrieval[k] += v
            criteria = [c for r in arm_rows for c in r["criteria"]]
            metrics[arm].update({
                "decision_match": expected_n - len(error_details[arm]),
                "decision_counts": dict(Counter(r["decision"] for r in arm_rows)),
                "criteria_match": criteria_match,
                "criteria_total": criteria_total,
                "criterion_accuracy": criteria_match / criteria_total,
                "decision_errors_by_protocol": dict(decision_errors_by_protocol),
                "criterion_errors_by_protocol": dict(errors_by_protocol),
                "criterion_status_confusion": dict(status_confusion),
                "model_calls": sum(r["trace"].get("model_calls", 0) for r in arm_rows),
                "prompt_tokens": sum(r["trace"].get("token_usage", {}).get("prompt", 0) for r in arm_rows),
                "completion_tokens": sum(r["trace"].get("token_usage", {}).get("completion", 0) for r in arm_rows),
                "truncated_criteria": sum(bool((c["coverage"].get("search_scope") or {}).get("truncated")) for c in criteria),
                "supplemented_criteria": sum(bool((c["coverage"].get("search_scope") or {}).get("supplements")) for c in criteria),
                "retrieval_totals": dict(retrieval),
            })
        (out / f"{label}_summary.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out / f"{label}_decision_errors.json").write_text(json.dumps(error_details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(label, json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
