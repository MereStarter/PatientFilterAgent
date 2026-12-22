"""自由文本 dev 实验：20 个 development 患者 × 7 份 text-only 协议 × S/C/D 三臂。

- 同一批自由文本书写（`data/p1_text_dev_complete`：notes/ + registration/ 的 .txt）
- 同一份自然语言协议（`protocols_text/*.json`：无 predicate / time_window / 显式编码）
- S：固定规则基线（fixed_text.py，无 LLM）
- C：同一 Agent 流程，无覆盖门
- D：同一 Agent 流程，启用覆盖门（文本检索覆盖账本 + 候选截断补查/转待复核）

输出：
- `results/text_only_scd{tag}.jsonl`（三臂合并，供 harness 评估）
- `results/results_text_only_scd{tag}.csv`、`results/summary_text_only_scd{tag}.json`
- 计划缓存：`results/text_only_plans/notes/<protocol_id>.json`
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.agent.fixed_text import run_fixed_text_patient
from src.agent.llm import LLMClient
from src.agent.loop import CriterionPlan, LeafPlan, PlanResult, build_semantic_plan
from src.agent.notes import run_text_patient
from src.agent.protocol import load_protocol
from src.agent.state import Concept, Criterion, Intent
from src.eval.harness import evaluate
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms

DEFAULT_NOTES_DIR = ROOT / "data/p1_text_dev_complete"
DEFAULT_TRUTH = DEFAULT_NOTES_DIR / "dev_truth_140.json"


def get_plan(path: Path, protocol: dict, terminology: Terminology,
             refresh: bool = False) -> PlanResult:
    client = LLMClient()
    if path.exists() and not refresh:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["protocol_id"] == protocol["protocol_id"]
                and data["model"] == client.model and data.get("mode") == "notes"):
            plans = []
            for item in data["plans"]:
                concept = dict(item["concept"])
                concept["codes"] = [tuple(c) for c in concept["codes"]]
                crit = Criterion(**item["criterion"])
                intent = Intent(**item["intent"])
                leaves = []
                for lf in item.get("leaves") or []:
                    lc = dict(lf["concept"])
                    lc["codes"] = [tuple(c) for c in lc["codes"]]
                    leaves.append(LeafPlan(
                        leaf_id=lf["leaf_id"], criterion_id=lf["criterion_id"],
                        criterion=Criterion(**lf["criterion"]),
                        intent=Intent(**lf["intent"]), concept=Concept(**lc)))
                if not leaves:
                    leaves = [LeafPlan(crit.criterion_id, crit.criterion_id, crit, intent,
                                       Concept(**concept))]
                plans.append(CriterionPlan(crit, intent, Concept(**concept), "",
                                           item.get("logic"), leaves))
            return PlanResult(plans=plans)
    start = time.monotonic()
    plan = build_semantic_plan(protocol, terminology, client)
    payload = {
        "protocol_id": protocol["protocol_id"], "model": client.model, "mode": "notes",
        "build_seconds": round(time.monotonic() - start, 2),
        "build_calls": client.calls, "build_usage": client.usage,
        "plans": [{"criterion": asdict(p.criterion), "intent": asdict(p.intent),
                   "concept": asdict(p.concept), "sql": "", "logic": p.logic,
                   "leaves": [{"leaf_id": lf.leaf_id, "criterion_id": lf.criterion_id,
                               "criterion": asdict(lf.criterion), "intent": asdict(lf.intent),
                               "concept": asdict(lf.concept)} for lf in p.leaves]}
                  for p in plan.plans],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan


def _run_case(arm: str, patient_id: str, protocol: dict, plan: PlanResult | None,
              notes_dir: Path, terminology: Terminology) -> dict:
    start = time.monotonic()
    if arm == "S":
        out = run_fixed_text_patient(patient_id, protocol, notes_dir)
    else:
        client = LLMClient()
        out = run_text_patient(patient_id, protocol["protocol_id"], plan, notes_dir, client,
                               as_of=str(protocol.get("as_of") or "2026-12-15"),
                               arm=arm, terminology=terminology)
        out["trace"]["model_calls"] = client.calls
    out["trace"]["seconds"] = round(time.monotonic() - start, 2)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--notes-dir", type=Path, default=DEFAULT_NOTES_DIR)
    ap.add_argument("--db", type=Path, default=ROOT / "data/p1/ehr.sqlite",
                    help="text mode terminology database (patient tables not required)")
    ap.add_argument("--truth", type=Path, default=DEFAULT_TRUTH)
    ap.add_argument("--tag", default="_complete")
    ap.add_argument("--arms", nargs="*", default=["S", "C", "D"])
    ap.add_argument("--protocols-dir", type=Path, default=ROOT / "protocols_text")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--refresh-plans", action="store_true")
    args = ap.parse_args()

    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    patients = sorted({r["patient_id"] for r in truth["records"]})
    protocol_ids = sorted({r["protocol_id"] for r in truth["records"]})
    if args.limit:
        patients = patients[:args.limit]
    protocols = {}
    for pid in protocol_ids:
        protocols[pid] = load_protocol(args.protocols_dir / f"{pid}.json")

    db = Database(str(args.db))
    terminology = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    plans: dict[str, PlanResult] = {}
    if any(a != "S" for a in args.arms):
        for pid, proto in protocols.items():
            path = ROOT / "results/text_only_plans/notes" / f"{pid}.json"
            plans[pid] = get_plan(path, proto, terminology, refresh=args.refresh_plans)
            print(f"[plan] {pid}: " + "; ".join(
                f"{p.criterion.criterion_id}->{p.criterion.predicate}" for p in plans[pid].plans),
                flush=True)

    rows: list[dict] = []
    for arm in args.arms:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {}
            for pid, proto in protocols.items():
                for patient_id in patients:
                    futures[pool.submit(
                        _run_case, arm, patient_id, proto, plans.get(pid),
                        args.notes_dir, terminology)] = (patient_id, pid)
            for fut in as_completed(futures):
                patient_id, pid = futures[fut]
                try:
                    out = fut.result()
                except Exception as exc:  # noqa: BLE001
                    print(f"[error] arm={arm} {patient_id[:8]} {pid}: "
                          f"{type(exc).__name__} {str(exc)[:200]}", file=sys.stderr, flush=True)
                    raise
                rows.append(out)
        print(f"[arm] {arm} done: {len(rows)} cumulative rows", flush=True)

    rows.sort(key=lambda r: (r["arm"], r["protocol_id"], r["patient_id"]))
    results_dir = ROOT / "results"
    results_dir.mkdir(exist_ok=True)
    out_path = results_dir / f"text_only_scd{args.tag}.jsonl"
    out_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                        encoding="utf-8")

    summary: dict = {"model": rows[0]["model"] if rows else None,
                     "patients": len(patients), "protocols": len(protocols),
                     "arms": args.arms}
    if args.limit == 0:
        summary.update(evaluate(args.truth, out_path,
                                results_dir / f"results_text_only_scd{args.tag}.csv"))
    # 逐条款状态准确率 / 覆盖/补查统计
    truth_by_key = {(r["patient_id"], r["protocol_id"]): r for r in truth["records"]}
    for arm in args.arms:
        arm_rows = [r for r in rows if r["arm"] == arm]
        c_total = c_ok = 0
        ex_true = ex_all = truncated = supplemented = 0
        for r in arm_rows:
            tr = truth_by_key[(r["patient_id"], r["protocol_id"])]
            for c in r["criteria"]:
                c_total += 1
                c_ok += c["status"] == tr["criteria"][c["criterion_id"]]
                cov = c["coverage"]
                ex_all += 1
                ex_true += bool(cov.get("exhaustive"))
                scope = cov.get("search_scope") or {}
                truncated += bool(scope.get("truncated"))
                supplemented += bool(scope.get("supplements"))
        summary.setdefault(arm, {})
        summary[arm].update({
            "criterion_accuracy": round(c_ok / c_total, 4) if c_total else None,
            "criteria_total": c_total,
            "criteria_match": c_ok,
            "coverage_exhaustive_rate": round(ex_true / ex_all, 4) if ex_all else None,
            "truncated_criteria_total": truncated,
            "supplemented_criteria_total": supplemented,
            "llm_calls_total": sum(r["trace"].get("model_calls", 0) for r in arm_rows),
            "prompt_tokens": sum(r["trace"].get("token_usage", {}).get("prompt", 0) for r in arm_rows),
            "completion_tokens": sum(r["trace"].get("token_usage", {}).get("completion", 0) for r in arm_rows),
        })
    summary_path = results_dir / f"summary_text_only_scd{args.tag}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
