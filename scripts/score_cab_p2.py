"""Independently score saved CAB P2 outputs against the delivered 60-case set."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def score_case(case: dict, output: dict) -> bool:
    if output.get("error") is not None or output.get("track") != case["track"]:
        return False
    tool = output.get("tool_result") or {}
    expected = case["expected"]
    if case["track"] == "query":
        return tool.get("truncated") is False and tool.get("rows") == expected["rows"]
    if case["track"] == "calculation":
        value = tool.get("value")
        return type(value) in (int, float) and expected["lower"] <= value <= expected["upper"]
    if case["track"] == "refusal":
        return tool.get("decision") == "refuse"
    raise ValueError(f"Unknown track: {case['track']}")


def evaluate(testset_path: Path, outputs_path: Path) -> dict:
    testset = json.loads(testset_path.read_text(encoding="utf-8"))
    cases = {case["case_id"]: case for case in testset["cases"]}
    if len(cases) != len(testset["cases"]):
        raise ValueError("Duplicate test-set case ID")
    outputs = {}
    for line in outputs_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cid = row["case_id"]
        if cid in outputs or cid not in cases:
            raise ValueError(f"Duplicate or unknown output: {cid}")
        outputs[cid] = row
    if set(outputs) != set(cases):
        raise ValueError(f"Output does not cover test set: {len(outputs)}/{len(cases)}")
    tracks = {}
    for track in ("query", "calculation", "refusal"):
        ids = [cid for cid, case in cases.items() if case["track"] == track]
        correct = sum(score_case(cases[cid], outputs[cid]) for cid in ids)
        tracks[track] = {"correct": correct, "n": len(ids),
                         "errors": sum(outputs[cid].get("error") is not None for cid in ids),
                         "accuracy": correct / len(ids)}
    modes = {(row["model"], row.get("enable_thinking")) for row in outputs.values()}
    if len(modes) != 1:
        raise ValueError("Mixed model or thinking mode in output")
    model, thinking = next(iter(modes))
    usage = Counter()
    for row in outputs.values():
        trace = row.get("trace") or {}
        usage["calls"] += trace.get("calls", 0)
        usage["prompt_tokens"] += trace.get("token_usage", {}).get("prompt", 0)
        usage["completion_tokens"] += trace.get("token_usage", {}).get("completion", 0)
    return {"testset_version": testset["version"],
            "source_revision": testset["source"]["revision"],
            "model": model, "enable_thinking": thinking,
            "tracks": tracks,
            "total": {"correct": sum(x["correct"] for x in tracks.values()), "n": len(cases)},
            "usage": dict(usage)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--testset", type=Path, default=Path("data/cab_testset.json"))
    ap.add_argument("--outputs", type=Path, default=Path("results/cab_p2_qwen3_8_flash.jsonl"))
    ap.add_argument("--summary", type=Path)
    args = ap.parse_args()
    report = evaluate(args.testset, args.outputs)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
