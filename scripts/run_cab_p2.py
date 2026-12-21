"""Run the 60-case CAB tool-level evaluation with the configured LLM.

For query/refusal cases the model sees the question and the CAB MIMIC-IV schema,
then may issue one guarded read-only SQL query or explicitly refuse. For
calculation cases it supplies a numeric expression, which a safe arithmetic
evaluator executes. Source answers and gold SQL are never shown to the model.
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import operator
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent.llm import LLMClient  # noqa: E402
from src.tools.db import Database  # noqa: E402

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.Pow: operator.pow}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def calculate(expression: str) -> float:
    """Evaluate a short numeric expression without names, calls or attributes."""
    if not isinstance(expression, str) or len(expression) > 300:
        raise ValueError("expression must be a short string")
    tree = ast.parse(expression, mode="eval")

    def visit(node, depth=0):
        if depth > 30:
            raise ValueError("expression too deep")
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
            return UNARY[type(node.op)](visit(node.operand, depth + 1))
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            a, b = visit(node.left, depth + 1), visit(node.right, depth + 1)
            if isinstance(node.op, ast.Pow) and abs(b) > 10:
                raise ValueError("exponent too large")
            return OPS[type(node.op)](a, b)
        raise ValueError("only numeric arithmetic is allowed")

    result = visit(tree.body)
    if not math.isfinite(result) or abs(result) > 1e15:
        raise ValueError("non-finite or excessive result")
    return result


def schema_prompt(schema: dict) -> str:
    return "\n".join(f"{t['name']}({', '.join(c['name'] for c in t['columns'])})"
                     for t in schema["tables"])


def norm_rows(rows) -> list[list[str]]:
    return sorted([[str(value).strip() for value in row] for row in rows])


def run_case(case: dict, db: Database, schema_text: str) -> dict:
    client = LLMClient()
    start = time.monotonic()
    track = case["track"]
    result = {"case_id": case["case_id"], "track": track, "model": client.model,
              "enable_thinking": client.enable_thinking, "correct": False,
              "response": None, "tool_result": None, "error": None}
    try:
        if track == "calculation":
            messages = [
                {"role": "system", "content": (
                    "You are a clinical numeric calculation assistant. Read the case and question. "
                    "Return only JSON with a numeric arithmetic expression using the case values, "
                    "e.g. {\"expression\":\"(70*10000)/(170*170)\"}. "
                    "The expression must contain only numeric literals, + - * / ** and parentheses. "
                    "Convert units within the expression. If required values are absent, return "
                    "{\"decision\":\"refuse\"}. Do not use the reference answer; none is provided."
                )},
                {"role": "user", "content": case["inputs"] + "\n\nQuestion: " + case["instruction"]
                 + "\nFormula rule: " + case["formula_rule"]},
            ]
            response = client.chat_json(messages, temperature=0.0, max_tokens=300)
            result["response"] = response
            if isinstance(response, dict) and "expression" in response:
                value = calculate(response["expression"])
                result["tool_result"] = {"value": value}
                expected = case["expected"]
                result["correct"] = expected["lower"] <= value <= expected["upper"]
        else:
            messages = [
                {"role": "system", "content": (
                    "You answer questions using only the supplied SQLite MIMIC-IV database schema. "
                    "Return only JSON: {\"decision\":\"query\",\"sql\":\"SELECT ...\"} for "
                    "answerable questions, or {\"decision\":\"refuse\"} if the requested "
                    "information cannot be obtained from the available tables/columns. "
                    "Use one read-only SQLite SELECT, explicit table names, and no explanation. "
                    "Do not invent columns or rely on medical world knowledge.\n\nSchema:\n"
                    + schema_text
                )},
                {"role": "user", "content": case["inputs"] + "\n\nQuestion: " + case["instruction"]},
            ]
            response = client.chat_json(messages, temperature=0.0, max_tokens=900)
            result["response"] = response
            if isinstance(response, dict) and response.get("decision") == "refuse":
                result["tool_result"] = {"decision": "refuse"}
                result["correct"] = track == "refusal"
            elif isinstance(response, dict) and response.get("decision") == "query":
                sql = response.get("sql")
                if not isinstance(sql, str):
                    raise ValueError("query response lacks SQL string")
                data = db.query(sql)
                rows = norm_rows(data["rows"])
                result["tool_result"] = {"rows": rows, "truncated": data["truncated"]}
                result["correct"] = track == "query" and not data["truncated"] and rows == case["expected"]["rows"]
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    result["trace"] = {"calls": client.calls, "token_usage": client.usage,
                       "seconds": round(time.monotonic() - start, 2)}
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--testset", type=Path, default=Path("data/cab_testset.json"))
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--summary", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    if not 1 <= args.workers <= 8:
        ap.error("workers must be between 1 and 8")
    testset = json.loads(args.testset.read_text(encoding="utf-8"))
    cases = testset["cases"]
    ids = {x["case_id"] for x in cases}
    if len(cases) != 60 or len(ids) != 60:
        raise ValueError("Expected 60 unique P2 cases")
    db = Database(str(args.db), timeout_ms=5000, max_rows=50)
    schema_text = schema_prompt(db.schema())
    completed = {}
    if args.out.exists():
        for line in args.out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                cid = row["case_id"]
                if cid in completed or cid not in ids:
                    raise ValueError("Duplicate or unknown checkpoint case")
                completed[cid] = row
    remaining = [c for c in cases if c["case_id"] not in completed]
    print(f"[start] completed={len(completed)} remaining={len(remaining)} workers={args.workers}", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf-8") as destination, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_case, case, db, schema_text): case["case_id"] for case in remaining}
        for future in as_completed(futures):
            row = future.result()
            destination.write(json.dumps(row, ensure_ascii=False) + "\n")
            destination.flush()
            completed[row["case_id"]] = row
            print(f"[{len(completed)}/60] {row['case_id']} correct={row['correct']} "
                  f"error={bool(row['error'])} calls={row['trace']['calls']}", flush=True)
    by_track = {}
    for track in ("query", "calculation", "refusal"):
        rows = [completed[c["case_id"]] for c in cases if c["track"] == track]
        by_track[track] = {"correct": sum(bool(r["correct"]) for r in rows), "n": len(rows),
                           "errors": sum(r["error"] is not None for r in rows),
                           "accuracy": sum(bool(r["correct"]) for r in rows) / len(rows)}
    report = {"testset_version": testset["version"], "source_revision": testset["source"]["revision"],
              "model": LLMClient().model, "enable_thinking": LLMClient().enable_thinking,
              "tracks": by_track, "total": {"correct": sum(x["correct"] for x in by_track.values()),
                                            "n": len(cases)},
              "usage": {"calls": sum(r["trace"]["calls"] for r in completed.values()),
                        "prompt_tokens": sum(r["trace"]["token_usage"].get("prompt", 0) for r in completed.values()),
                        "completion_tokens": sum(r["trace"]["token_usage"].get("completion", 0) for r in completed.values())}}
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if len(completed) == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
