"""Text-only 协议 + 开发集 20 人的两种输入模式实验。

两种模式（同一套 text-only 协议 `protocols_text/`，同一套 20 位 development 患者）：
- `T-SQL`  ：SQLite 可见库 `data/p1/ehr.sqlite`（SQL 检索 + 确定性裁决）
- `T-NOTES`：自由文本病历 `data/p1_clinical_text_dev/`（通读文书 + LLM 抽证据 + quote 校验 + 确定性裁决）

输出：
- `results/text_only_dev_sql.jsonl`、`results/text_only_dev_notes.jsonl`
- `results/text_only_plans/{sql,notes}/<protocol_id>.json`
- 评估（harness）：SQL 对结构化 dev 真值；NOTES 对文本可见 dev 真值 `text_truth_dev.json`
- `results/results_text_only_dev.csv`、`results/summary_text_only_dev.json`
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

from src.agent.llm import LLMClient
from src.agent.loop import (ArmConfig, CriterionPlan, PlanResult, build_plan,
                            build_semantic_plan, run_patient)
from src.agent.notes import run_text_patient
from src.agent.protocol import load_protocol
from src.agent.state import Concept, Criterion, Intent
from src.eval.harness import evaluate
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms

PROTOCOLS = [
    "PROTO-TRIAL-HEALTHY-001.json",
    "PROTO-TRIAL-OBESITY-001.json",
    "PROTO-TRIAL-HTN-001.json",
    "PROTO-MEDICARE-IBT-001.json",
]
TEXT_DB = ROOT / "data/p1/ehr.sqlite"
COHORT = ROOT / "data/p1/cohort.json"
STRUCTURED_GT = ROOT / "data/p1/ground_truth.json"
DEFAULT_NOTES_DIR = ROOT / "data/p1_clinical_text_dev"


def get_plan(path: Path, protocol: dict, terminology: Terminology, client: LLMClient,
             mode: str, db: Database | None, refresh: bool = False) -> PlanResult:
    if path.exists() and not refresh:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["protocol_id"] == protocol["protocol_id"]
                and data["model"] == client.model
                and data.get("mode", "sql") == mode):
            plans = []
            for item in data["plans"]:
                concept = dict(item["concept"])
                concept["codes"] = [tuple(c) for c in concept["codes"]]
                plans.append(CriterionPlan(Criterion(**item["criterion"]),
                                           Intent(**item["intent"]),
                                           Concept(**concept), item["sql"]))
            return PlanResult(plans=plans)
    start = time.monotonic()
    if mode == "sql":
        assert db is not None
        plan = build_plan(protocol, db, terminology, client)
    else:
        plan = build_semantic_plan(protocol, terminology, client)
    payload = {
        "protocol_id": protocol["protocol_id"],
        "model": client.model,
        "mode": mode,
        "build_seconds": round(time.monotonic() - start, 2),
        "build_calls": client.calls,
        "build_usage": client.usage,
        "plans": [{"criterion": asdict(p.criterion), "intent": asdict(p.intent),
                   "concept": asdict(p.concept), "sql": p.sql} for p in plan.plans],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan


def _run_sql_case(pid: str, protocol_id: str, plan: PlanResult, db_path: str,
                  arm: str) -> dict:
    db = Database(db_path)
    client = LLMClient()
    start = time.monotonic()
    out = run_patient(pid, protocol_id, plan, db, client,
                      ArmConfig(arm=arm, use_gate=True))
    out["trace"]["model_calls"] = client.calls
    out["trace"]["seconds"] = round(time.monotonic() - start, 2)
    return out


def _run_notes_case(pid: str, protocol_id: str, plan: PlanResult, as_of: str,
                    terminology: Terminology, arm: str, notes_dir: str) -> dict:
    client = LLMClient()
    start = time.monotonic()
    out = run_text_patient(pid, protocol_id, plan, notes_dir, client,
                           as_of=as_of, arm=arm, terminology=terminology)
    out["trace"]["model_calls"] = client.calls
    out["trace"]["seconds"] = round(time.monotonic() - start, 2)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 位患者（调试用）")
    ap.add_argument("--protocols", nargs="*", default=PROTOCOLS)
    ap.add_argument("--refresh-plans", action="store_true", help="忽略已保存计划重新构建")
    ap.add_argument("--notes-dir", type=Path, default=DEFAULT_NOTES_DIR)
    ap.add_argument("--text-truth", type=Path, default=None,
                    help="文本可见 dev 真值（默认 <notes-dir>/text_truth_dev.json）")
    ap.add_argument("--tag", default="", help="输出文件名后缀（如 _complete）")
    args = ap.parse_args()
    notes_dir = args.notes_dir
    text_truth = args.text_truth or (notes_dir / "text_truth_dev.json")
    tag = args.tag
    if not 1 <= args.workers <= 8:
        ap.error("workers must be 1..8")

    dev = sorted(json.loads(COHORT.read_text(encoding="utf-8"))["development"])
    if args.limit:
        dev = dev[:args.limit]
    db = Database(str(TEXT_DB))
    terminology = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))

    results_dir = ROOT / "results"
    results_dir.mkdir(exist_ok=True)
    protocols = [load_protocol(ROOT / "protocols_text" / name) for name in args.protocols]
    as_of = [str(p.get("as_of") or "2026-12-15") for p in protocols]

    # --- T-SQL ---
    sql_plans: dict[str, PlanResult] = {}
    for proto, aso in zip(protocols, as_of):
        client = LLMClient()
        path = results_dir / "text_only_plans/sql" / f"{proto['protocol_id']}.json"
        sql_plans[proto["protocol_id"]] = get_plan(path, proto, terminology, client, "sql", db,
                                                    refresh=args.refresh_plans)
        print(f"[plan-sql] {proto['protocol_id']} calls={client.calls} "
              f"preds={[p.criterion.predicate for p in sql_plans[proto['protocol_id']].plans]}",
              flush=True)

    sql_rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}
        for proto in protocols:
            plan = sql_plans[proto["protocol_id"]]
            for pid in dev:
                futures[pool.submit(_run_sql_case, pid, proto["protocol_id"], plan,
                                    str(TEXT_DB), "T-SQL")] = (pid, proto["protocol_id"])
        for fut in as_completed(futures):
            pid, protocol_id = futures[fut]
            try:
                out = fut.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[error-sql] {pid[:8]} {protocol_id}: {type(exc).__name__} {str(exc)[:200]}",
                      flush=True)
                raise
            sql_rows.append(out)
            print(f"[sql] {pid[:8]} {protocol_id.replace('PROTO-', '')} -> {out['decision']}",
                  flush=True)
    sql_rows.sort(key=lambda r: (r["protocol_id"], r["patient_id"]))
    sql_out = results_dir / f"text_only_dev{tag}_sql.jsonl"
    sql_out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sql_rows),
                       encoding="utf-8")

    # --- T-NOTES ---
    notes_plans: dict[str, PlanResult] = {}
    for proto in protocols:
        client = LLMClient()
        path = results_dir / "text_only_plans/notes" / f"{proto['protocol_id']}.json"
        notes_plans[proto["protocol_id"]] = get_plan(path, proto, terminology, client, "notes", None,
                                                      refresh=args.refresh_plans)
        print(f"[plan-notes] {proto['protocol_id']} calls={client.calls} "
              f"preds={[p.criterion.predicate for p in notes_plans[proto['protocol_id']].plans]}",
              flush=True)

    notes_rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}
        for proto, aso in zip(protocols, as_of):
            plan = notes_plans[proto["protocol_id"]]
            for pid in dev:
                futures[pool.submit(_run_notes_case, pid, proto["protocol_id"], plan, aso,
                                    terminology, "T-NOTES", str(notes_dir))] = (pid, proto["protocol_id"])
        for fut in as_completed(futures):
            pid, protocol_id = futures[fut]
            try:
                out = fut.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[error-notes] {pid[:8]} {protocol_id}: {type(exc).__name__} {str(exc)[:200]}",
                      flush=True)
                raise
            notes_rows.append(out)
            print(f"[notes] {pid[:8]} {protocol_id.replace('PROTO-', '')} -> {out['decision']}",
                  flush=True)
    notes_rows.sort(key=lambda r: (r["protocol_id"], r["patient_id"]))
    notes_out = results_dir / f"text_only_dev{tag}_notes.jsonl"
    notes_out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in notes_rows),
                         encoding="utf-8")

    # --- 评估 ---
    dev_set = set(dev)
    gt = json.loads(STRUCTURED_GT.read_text(encoding="utf-8"))
    dev_truth = {
        "version": "p1-dev-truth-v1",
        "records": [r for r in gt["records"] if r["patient_id"] in dev_set],
    }
    dev_truth_path = results_dir / "p1_dev_truth.json"
    dev_truth_path.write_text(json.dumps(dev_truth, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")

    summary: dict = {"model": sql_rows[0]["model"] if sql_rows else None,
                     "patients": len(dev), "protocols": len(protocols)}
    if args.limit == 0:
        summary["T-SQL"] = evaluate(dev_truth_path, sql_out,
                                    results_dir / f"results_text_only_dev{tag}_sql.csv")["T-SQL"]
        summary["T-NOTES"] = evaluate(text_truth, notes_out,
                                      results_dir / f"results_text_only_dev{tag}_notes.csv")["T-NOTES"]

    # 逐条款状态对比
    for arm, truth_path, rows in (
        ("T-SQL", dev_truth_path, sql_rows),
        ("T-NOTES", text_truth, notes_rows),
    ):
        truth = {(r["patient_id"], r["protocol_id"]): r
                 for r in json.loads(truth_path.read_text(encoding="utf-8"))["records"]}
        crit_total = crit_ok = dec_total = dec_ok = 0
        mismatches = []
        for row in rows:
            tr = truth.get((row["patient_id"], row["protocol_id"]))
            if tr is None:
                continue
            expected = tr["true_decision"] if tr["evidence_sufficient"] else "pending_review"
            dec_total += 1
            dec_ok += row["decision"] == expected
            if row["decision"] != expected:
                mismatches.append({
                    "patient_id": row["patient_id"], "protocol_id": row["protocol_id"],
                    "expected": expected, "decision": row["decision"],
                    "criteria": {c["criterion_id"]: c["status"] for c in row["criteria"]},
                    "truth_criteria": tr["criteria"],
                })
            for c in row["criteria"]:
                if "criteria" in tr and c["criterion_id"] in tr["criteria"]:
                    crit_total += 1
                    crit_ok += c["status"] == tr["criteria"][c["criterion_id"]]
        summary[arm].update({
            "decision_accuracy": round(dec_ok / dec_total, 4) if dec_total else None,
            "criterion_accuracy": round(crit_ok / crit_total, 4) if crit_total else None,
            "decision_mismatches": mismatches,
        })

    out_summary = results_dir / f"summary_text_only_dev{tag}.json"
    out_summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
