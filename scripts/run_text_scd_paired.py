"""严格配对 C/D 自由文本运行器：共享首次检索/解析/抽取，仅 D 执行覆盖门补查。

用法（例如真实风格 v2 dev / 冻结 test）：
  python scripts/run_text_scd_paired.py --notes-dir results/p1_narrative_full_dev \
    --truth data/p1_realistic/development_truth.json --protocols-dir protocols_realistic \
    --outdir results/p1_realistic_paired_dev --db results/tmp/terminology_only.sqlite
输出：
  - <outdir>/C.jsonl, D.jsonl（共享同一份首次结果，D 仅补查截断叶节点）
  - <outdir>/paired_diff.json（补查前后差异：覆盖/证据/叶状态/裁决）
  - <outdir>/summary.json（harness 指标 + 配对统计）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_text_scd_dev import get_plan
from src.agent.llm import LLMClient
from src.agent.notes import run_text_paired
from src.agent.protocol import load_protocol
from src.eval.harness import evaluate
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


def _case_diff(c: dict, d: dict) -> dict | None:
    crit_diffs = []
    for cc, dc in zip(c["criteria"], d["criteria"]):
        if (cc["status"] != dc["status"]
                or cc["coverage"]["exhaustive"] != dc["coverage"]["exhaustive"]
                or (cc["coverage"].get("search_scope") or {}).get("supplements")):
            crit_diffs.append({
                "criterion_id": cc["criterion_id"],
                "c_status": cc["status"], "d_status": dc["status"],
                "c_exhaustive": cc["coverage"]["exhaustive"],
                "d_exhaustive": dc["coverage"]["exhaustive"],
                "c_truncated": (cc["coverage"].get("search_scope") or {}).get("truncated"),
                "supplements": (dc["coverage"].get("search_scope") or {}).get("supplements", []),
                "c_evidence": [e["row_ref"] for e in cc.get("evidence", [])],
                "d_evidence": [e["row_ref"] for e in dc.get("evidence", [])],
            })
    if not crit_diffs and c["decision"] == d["decision"]:
        return None
    return {"patient_id": c["patient_id"], "protocol_id": c["protocol_id"],
            "c_decision": c["decision"], "d_decision": d["decision"],
            "criteria": crit_diffs}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--notes-dir", type=Path, required=True)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--protocols-dir", type=Path, default=ROOT / "protocols_realistic")
    ap.add_argument("--db", type=Path, default=ROOT / "results/tmp/terminology_only.sqlite")
    ap.add_argument("--plans-dir", type=Path, default=ROOT / "results/text_only_plans/notes")
    ap.add_argument("--outdir", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--refresh-plans", action="store_true")
    args = ap.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    patients = sorted({r["patient_id"] for r in truth["records"]})
    if args.limit:
        patients = patients[:args.limit]
    protocol_ids = sorted({r["protocol_id"] for r in truth["records"]})
    protocols = {pid: load_protocol(args.protocols_dir / f"{pid}.json") for pid in protocol_ids}
    db = Database(str(args.db))
    terminology = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    plans = {}
    for pid, proto in protocols.items():
        plans[pid] = get_plan(args.plans_dir / f"{pid}.json", proto, terminology,
                              refresh=args.refresh_plans)
        print(f"[plan] {pid}: " + "; ".join(
            f"{p.criterion.criterion_id}({len(p.leaves)} leaves)" for p in plans[pid].plans), flush=True)

    def run_one(pid: str, proto_id: str) -> tuple[dict, dict, float]:
        start = time.monotonic()
        client = LLMClient()
        c_out, d_out = run_text_paired(pid, proto_id, plans[proto_id], args.notes_dir,
                                       client, as_of="2026-12-15", terminology=terminology)
        calls = client.calls
        c_out["trace"]["model_calls"] = calls
        d_out["trace"]["model_calls"] = calls
        return c_out, d_out, round(time.monotonic() - start, 2)

    rows_c, rows_d, diffs = [], [], []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_one, pid, proto_id): (pid, proto_id)
                   for proto_id in protocol_ids for pid in patients}
        for fut in as_completed(futures):
            pid, proto_id = futures[fut]
            c_out, d_out, sec = fut.result()
            c_out["trace"]["seconds"] = sec
            d_out["trace"]["seconds"] = sec
            rows_c.append(c_out)
            rows_d.append(d_out)
            diff = _case_diff(c_out, d_out)
            if diff:
                diffs.append(diff)
    rows_c.sort(key=lambda r: (r["protocol_id"], r["patient_id"]))
    rows_d.sort(key=lambda r: (r["protocol_id"], r["patient_id"]))
    (args.outdir / "C.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_c), encoding="utf-8")
    (args.outdir / "D.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_d), encoding="utf-8")
    diffs.sort(key=lambda d: (d["protocol_id"], d["patient_id"]))
    (args.outdir / "paired_diff.json").write_text(
        json.dumps(diffs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    combined = args.outdir / "paired_arms.jsonl"
    combined.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_c + rows_d),
        encoding="utf-8")
    summary: dict = {}
    if args.limit == 0:
        summary.update(evaluate(args.truth, combined, args.outdir / "results_paired.csv"))
    paired_rows = [r for r in rows_c]
    supp_cases = {
        (r["patient_id"], r["protocol_id"]) for r in rows_d
        if any((c["coverage"].get("search_scope") or {}).get("supplements")
               for c in r["criteria"])
    }
    summary["paired"] = {
        "cases": len(paired_rows),
        "cases_with_any_supplement": len(supp_cases),
        "criteria_with_supplement": sum(
            1 for r in rows_d for c in r["criteria"]
            if (c["coverage"].get("search_scope") or {}).get("supplements")),
        "decision_changed": sum(1 for d in diffs if d["c_decision"] != d["d_decision"]),
        "criterion_status_changed": sum(
            1 for d in diffs for c in d["criteria"] if c["c_status"] != c["d_status"]),
        "diff_cases": len(diffs),
        "shared_initial": True,
        "model_calls": sum(r["trace"].get("model_calls", 0) for r in rows_c),
    }
    (args.outdir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
