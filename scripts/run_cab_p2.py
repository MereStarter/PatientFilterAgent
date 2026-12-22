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


QUERY_SYSTEM = (
    "You answer questions using only the supplied SQLite MIMIC-IV database schema. "
    "Return only one JSON object: {\"decision\":\"query\",\"sql\":\"SELECT ...\"} for answerable "
    "questions, or {\"decision\":\"refuse\"} ONLY if the requested information cannot be obtained "
    "from the available tables/columns. Use one read-only SQLite SELECT (no WITH/CTE, no comments, "
    "no explanation, no semicolon). Do not invent columns.\n\n"
    "CAB-MIMIC-IV conventions (follow unless the question clearly says otherwise):\n"
    "- Answer single-value questions with exactly ONE column and ONE row (use MIN/MAX/AVG/SUM/COUNT, "
    "or ORDER BY ... LIMIT 1). Do NOT return raw rows with extra columns unless asked for a list.\n"
    "- Yes/No questions: return 1/0 via `SELECT COUNT(*)>0 FROM ... WHERE ...` (not 'yes'/'no').\n"
    "- Exact concept labels live in dictionary tables: use `LOWER(d_items.label)=LOWER('<label>')` "
    "(and d_items.linksto='chartevents' for chartevents), `d_labitems.label`, "
    "`d_icd_diagnoses.long_title`, `d_icd_procedures.long_title`. Match labels case-insensitively; "
    "do not rely on LIKE if an exact label is given.\n"
    "- Patient linkage: `admissions.subject_id`. Many child tables also have subject_id, but when a "
    "table lacks it (or to be safe) connect via `hadm_id IN (SELECT hadm_id FROM admissions WHERE "
    "subject_id = <id>)`; for ICU `chartevents` connect via `stay_id IN (SELECT stay_id FROM icustays "
    "WHERE hadm_id IN (SELECT hadm_id FROM admissions WHERE subject_id=<id>))`.\n"
    "- 'Current patient' = `admissions.dischtime IS NULL`. A 'hospital encounter/visit' with a "
    "completed discharge = `dischtime IS NOT NULL`; 'first/last hospital visit' = ORDER BY admittime "
    "ASC/DESC LIMIT 1 among those. Use `admissions.age` for age at admission.\n"
    "- ICU measurements: `chartevents.valuenum` joined to `d_items` via `itemid` where "
    "`d_items.linksto='chartevents'` and case-insensitive exact label; canonical MIMIC labels are "
    "lower-case: 'daily weight' (weight), 'temperature celsius' (Celsius temperature), 'height (cm)' "
    "(height), 'heart rate', 'respiratory rate', 'oxygen saturation'. Do not use LIKE '%weight%' for "
    "weights; connect chartevents via `stay_id IN (SELECT stay_id FROM icustays WHERE hadm_id IN "
    "(SELECT hadm_id FROM admissions WHERE subject_id=<id>))` and filter `valuenum IS NOT NULL`.\n"
    "- Labs: `labevents.valuenum` joined to `d_labitems.itemid` (label); microbiology: "
    "`microbiologyevents` with `spec_type_desc` (specimen type), `test_name` (test name), `org_name` "
    "(organism). Add `IS NOT NULL` when asked for a value/organism unless absence is the question.\n"
    "- Relative time: use SQLite `current_time` (not date('now')): 'since N days/months ago' -> "
    "`datetime(col) >= datetime(current_time,'-N day/month')`; 'last year/previous year' -> "
    "`datetime(col,'start of year') = datetime(current_time,'start of year','-1 year')`. Explicit "
    "month/year like 04/2100 or 2100 -> `strftime('%Y-%m',col)='2100-04'` / `strftime('%Y',col)='2100'`.\n"
    "- Cost: (a) 'cost for diagnosis/procedure' single-event lookup -> `SELECT DISTINCT cost.cost` with "
    "`event_type='diagnoses_icd'`/`'procedures_icd'` and `event_id = diagnoses_icd.row_id`/`procedures_icd.row_id` "
    "(do NOT SUM across hadm_id); (b) 'minimum/maximum total cost to the hospital involving diagnosis/procedure' "
    "-> total cost per hospital stay = `SUM(cost.cost)` from the WHOLE `cost` table WHERE `cost.hadm_id IN "
    "(SELECT hadm_id FROM diagnoses_icd/procedures_icd WHERE icd_code=(SELECT icd_code FROM "
    "d_icd_diagnoses/d_icd_procedures WHERE LOWER(long_title)=LOWER('<label>')))` (do NOT join `cost.event_id`; "
    "do NOT restrict cost rows to diagnosis events), optionally `AND strftime('%Y',cost.chargetime) >= '<year>'` "
    "if a year is stated, GROUP BY cost.hadm_id; then `SELECT MIN(total)`/`MAX(total)` over those per-hadm_id "
    "totals.\n"
    "- Ranking/frequency questions ('most/least frequently', 'top N ...'): return only the item's name "
    "column (one column, one row) for the top-ranked item using `ORDER BY COUNT(*) DESC LIMIT 1`; do not "
    "include the count column or multiple columns.\n"
    "- 'first/last hospital encounter' for a patient: use admissions rows with `dischtime IS NOT NULL`, "
    "`ORDER BY admittime ASC/DESC LIMIT 1`; for chartevents of that encounter use its hadm_id -> icustays "
    "stay_id.\n"
    "- 'Same hospital encounter/visit' = same `hadm_id` (and comparable date conditions if stated); "
    "prefer explicit subqueries/joins over CTEs.\n"
    "- Do not refuse just because the concept is rare, an aggregate, an unusual wording, or could "
    "return empty/None; only refuse if no schema table/column can possibly hold the requested "
    "information (e.g. external/future knowledge not in DB).\n\n"
    "Schema:\n"
)


def _query_attempt(client: LLMClient, base_messages: list[dict], max_tokens: int) -> tuple[dict | None, Exception | None]:
    try:
        resp = client.chat_json(base_messages, temperature=0.0, max_tokens=max_tokens)
        if isinstance(resp, dict):
            return resp, None
        return None, ValueError("response is not a JSON object")
    except Exception as exc:  # noqa: BLE001
        return None, exc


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
                {"role": "system", "content": QUERY_SYSTEM + schema_text},
                {"role": "user", "content": case["inputs"] + "\n\nQuestion: " + case["instruction"]},
            ]
            feedback = ""
            last_exc: Exception | None = None
            for attempt in range(3):
                attempt_messages = list(messages)
                if feedback:
                    attempt_messages.append({
                        "role": "user",
                        "content": ("上一次失败：" + feedback[:300] +
                                    "。请修正后只输出一个 JSON 对象（query 或 refuse；SQL 必须单条 SELECT、"
                                    "不用 WITH、只返回一个核心列/行）；不要解释。")})
                response, exc = _query_attempt(client, attempt_messages,
                                               max_tokens=2200 if attempt == 0 else 3000)
                result["response"] = response
                if exc is not None:
                    last_exc = exc
                    feedback = f"JSON 解析失败：{type(exc).__name__}: {str(exc)[:150]}"
                    continue
                if not isinstance(response, dict):
                    feedback = "响应不是 JSON 对象"
                    continue
                decision = response.get("decision")
                if decision == "refuse":
                    result["tool_result"] = {"decision": "refuse"}
                    result["correct"] = track == "refusal"
                    break
                if decision != "query":
                    feedback = "JSON 缺少 decision（只能是 query 或 refuse）"
                    continue
                sql = response.get("sql")
                if not isinstance(sql, str) or not sql.strip():
                    feedback = "缺少 SQL 字符串"
                    continue
                try:
                    data = db.query(sql)
                except Exception as qexc:  # noqa: BLE001
                    last_exc = qexc
                    feedback = f"SQL 执行/校验失败：{type(qexc).__name__}: {str(qexc)[:220]}"
                    continue
                rows = norm_rows(data["rows"])
                result["tool_result"] = {"rows": rows, "truncated": data["truncated"]}
                result["correct"] = track == "query" and not data["truncated"] and rows == case["expected"]["rows"]
                break
            if not result["response"] and last_exc is not None:
                result["error"] = f"{type(last_exc).__name__}: {str(last_exc)[:300]}"
            elif result["response"] is None and last_exc is not None:
                result["error"] = f"{type(last_exc).__name__}: {str(last_exc)[:300]}"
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
    if not cases or len(cases) != len(ids):
        raise ValueError("Expected non-empty unique cases")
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
            print(f"[{len(completed)}/{len(cases)}] {row['case_id']} correct={row['correct']} "
                  f"error={bool(row['error'])} calls={row['trace']['calls']}", flush=True)
    by_track = {}
    for track in sorted({c["track"] for c in cases}):
        rows = [completed[c["case_id"]] for c in cases if c["track"] == track]
        by_track[track] = {"correct": sum(bool(r["correct"]) for r in rows), "n": len(rows),
                           "errors": sum(r["error"] is not None for r in rows),
                           "accuracy": (sum(bool(r["correct"]) for r in rows) / len(rows)) if rows else 0.0}
    report = {"testset_version": testset["version"],
              "source_revision": testset.get("source", {}).get("revision", testset.get("source", {}).get("split", "dev")),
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
