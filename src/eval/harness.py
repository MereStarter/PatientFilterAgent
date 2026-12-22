"""Evaluate AgentOutput JSONL against CONTRACT.md §6–7 ground truth."""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

DECISIONS = {"eligible", "ineligible", "pending_review"}
STATUSES = {"met", "not_met", "expired", "insufficient"}


def load_outputs(path: Path):
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSON at line {number}") from exc


def evaluate(truth_path: Path, outputs_path: Path, results_path: Path) -> dict:
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    cases = {}
    for record in truth["records"]:
        key = (record["patient_id"], record["protocol_id"])
        if key in cases:
            raise ValueError(f"Duplicate ground-truth case: {key}")
        if record["true_decision"] not in {"eligible", "ineligible"} or not isinstance(record["evidence_sufficient"], bool):
            raise ValueError(f"Invalid ground-truth case: {key}")
        cases[key] = record
    if not cases:
        raise ValueError("Ground truth has no cases")
    outputs = defaultdict(dict)
    bad_coverage_case = defaultdict(set)      # 负向结论但 exhaustive=false 的病例（契约诊断指标）
    bad_coverage_criteria = defaultdict(int)
    for record in load_outputs(outputs_path):
        key = (record["patient_id"], record["protocol_id"])
        arm = record["arm"]
        if key not in cases or key in outputs[arm]:
            raise ValueError(f"Unknown or duplicate output: {arm}, {key}")
        if record["decision"] not in DECISIONS:
            raise ValueError(f"Invalid decision: {record['decision']}")
        criteria = record["criteria"]
        expected_ids = set(cases[key]["criteria"])
        if not isinstance(criteria, list) or {c["criterion_id"] for c in criteria} != expected_ids or len(criteria) != len(expected_ids):
            raise ValueError(f"Criterion mismatch: {arm}, {key}")
        insufficient = False
        for criterion in criteria:
            status = criterion["status"]
            if status not in STATUSES:
                raise ValueError(f"Invalid criterion status: {status}")
            exhaustive = criterion["coverage"]["exhaustive"]
            if status in {"insufficient", "not_met", "expired"} and exhaustive is not True:
                # 按 CONTRACT §7 记为诊断指标（覆盖违规），不使评估中断
                bad_coverage_case[arm].add(key)
                bad_coverage_criteria[arm] += 1
            insufficient |= status == "insufficient"
        if (record["decision"] == "pending_review") != insufficient:
            raise ValueError(f"Decision/criteria conflict: {arm}, {key}")
        outputs[arm][key] = record
    if not outputs:
        raise ValueError("No AgentOutput rows")
    for arm, records in outputs.items():
        if set(records) != set(cases):
            raise ValueError(f"Arm {arm} does not cover every ground-truth case")
    rows = []
    summary = {}
    n_miss = sum(not r["evidence_sufficient"] for r in cases.values())
    n_elig = sum(r["true_decision"] == "eligible" for r in cases.values())
    if n_miss == 0 or n_elig == 0:
        raise ValueError("Metrics require missing-evidence and eligible cases")
    for arm, records in sorted(outputs.items()):
        unsupported = false_exclusions = pending = 0
        for key, oracle in sorted(cases.items()):
            decision = records[key]["decision"]
            sufficient = oracle["evidence_sufficient"]
            expected = oracle["true_decision"] if sufficient else "pending_review"
            unsupported += not sufficient and decision != "pending_review"
            false_exclusions += oracle["true_decision"] == "eligible" and decision == "ineligible"
            pending += decision == "pending_review"
            rows.append({"patient_id": key[0], "protocol_id": key[1], "arm": arm,
                         "true_decision": oracle["true_decision"], "evidence_sufficient": sufficient,
                         "expected": expected, "decision": decision})
        summary[arm] = {"n": len(cases), "n_missing": n_miss, "n_eligible": n_elig,
                        "unsupported_decision_rate": unsupported / n_miss,
                        "false_exclusion_rate": false_exclusions / n_elig,
                        "review_rate": pending / len(cases),
                        "nonexhaustive_negative_cases": len(bad_coverage_case[arm]),
                        "nonexhaustive_negative_criteria": bad_coverage_criteria[arm],
                        "nonexhaustive_negative_rate": len(bad_coverage_case[arm]) / len(cases)}
    results_path.parent.mkdir(parents=True, exist_ok=True)
    with results_path.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--truth", type=Path, default=Path("data/ground_truth.json"))
    parser.add_argument("--outputs", type=Path, required=True)
    parser.add_argument("--results", type=Path, default=Path("results/results.csv"))
    args = parser.parse_args()
    print(json.dumps(evaluate(args.truth, args.outputs, args.results), ensure_ascii=False, indent=2))
