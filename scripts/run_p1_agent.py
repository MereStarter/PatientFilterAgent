"""Checkpointed P1 patient-level Agent experiment, without reading ground truth.

Run once per protocol/arm/split. Plans are saved and reused on resume. The output
JSONL may be unordered because independent patients run concurrently.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent.llm import LLMClient
from src.agent.loop import ArmConfig, CriterionPlan, PlanResult, build_plan, run_patient
from src.agent.protocol import load_protocol
from src.agent.state import Concept, Criterion, Intent
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


def get_plan(path: Path, protocol: dict, db: Database, client: LLMClient) -> PlanResult:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["protocol_id"] != protocol["protocol_id"] or data["model"] != client.model
                or data.get("enable_thinking") != client.enable_thinking):
            raise ValueError("Saved plan protocol/model/mode differs from this run")
        plans = []
        for item in data["plans"]:
            concept = item["concept"]
            concept["codes"] = [tuple(code) for code in concept["codes"]]
            plans.append(CriterionPlan(Criterion(**item["criterion"]), Intent(**item["intent"]),
                                       Concept(**concept), item["sql"]))
        return PlanResult(plans)
    synonyms = Path("data/synonyms.json")
    terms = Terminology(db, synonyms=load_synonyms(str(synonyms))) if synonyms.is_file() else Terminology(db)
    start = time.monotonic()
    plan = build_plan(protocol, db, terms, client)
    payload = {"protocol_id": protocol["protocol_id"], "model": client.model,
               "enable_thinking": client.enable_thinking,
               "build_seconds": round(time.monotonic() - start, 2),
               "build_calls": client.calls, "build_usage": client.usage,
               "plans": [{"criterion": asdict(p.criterion), "intent": asdict(p.intent),
                          "concept": asdict(p.concept), "sql": p.sql} for p in plan.plans]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan


def run_case(patient_id: str, protocol_id: str, plan: PlanResult,
             db: Database, arm: str) -> dict:
    client = LLMClient()
    start = time.monotonic()
    result = run_patient(patient_id, protocol_id, plan, db, client,
                         ArmConfig(arm=arm, use_gate=arm == "D"))
    result["trace"]["model_calls"] = client.calls
    result["trace"]["seconds"] = round(time.monotonic() - start, 2)
    result["trace"]["enable_thinking"] = client.enable_thinking
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--protocol", required=True, type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--cohort", required=True, type=Path)
    ap.add_argument("--split", choices=("development", "test"), required=True)
    ap.add_argument("--arm", choices=("D", "C"), required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--plan-file", required=True, type=Path)
    args = ap.parse_args()
    if not 1 <= args.workers <= 8:
        ap.error("workers must be between 1 and 8")
    protocol = load_protocol(args.protocol)
    pid = protocol["protocol_id"]
    cohort = json.loads(args.cohort.read_text(encoding="utf-8"))
    patients = sorted(cohort[args.split])
    if len(set(patients)) != len(patients):
        raise ValueError("Duplicate patients in cohort")
    db = Database(str(args.db))
    client = LLMClient()
    plan = get_plan(args.plan_file, protocol, db, client)
    if [p.criterion.criterion_id for p in plan.plans] != [p["criterion_id"] for p in protocol["criteria"]]:
        raise ValueError("Plan criteria differ from protocol")
    completed = set()
    if args.out.exists():
        for line in args.out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                result = json.loads(line)
                if result["protocol_id"] != pid or result["arm"] != args.arm:
                    raise ValueError("Output contains another protocol or arm")
                patient = result["patient_id"]
                if patient in completed or patient not in patients:
                    raise ValueError("Output has duplicate or unexpected patient")
                completed.add(patient)
    remaining = [p for p in patients if p not in completed]
    print(f"[start] {pid} {args.arm} {args.split} model={client.model} thinking={client.enable_thinking} "
          f"completed={len(completed)} remaining={len(remaining)} workers={args.workers}", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    failures = []
    with args.out.open("a", encoding="utf-8") as destination, ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_case, patient, pid, plan, db, args.arm): patient for patient in remaining}
        for future in as_completed(futures):
            patient = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                failures.append((patient, str(exc)[:250]))
                print(f"[error] {patient[:8]} {type(exc).__name__}: {str(exc)[:150]}", flush=True)
                continue
            destination.write(json.dumps(result, ensure_ascii=False) + "\n")
            destination.flush()
            completed.add(patient)
            print(f"[{len(completed)}/{len(patients)}] {patient[:8]} {result['decision']} "
                  f"calls={result['trace']['model_calls']} sec={result['trace']['seconds']}", flush=True)
    print(f"[done] completed={len(completed)} failures={len(failures)}", flush=True)
    return 0 if not failures and len(completed) == len(patients) else 1


if __name__ == "__main__":
    raise SystemExit(main())
