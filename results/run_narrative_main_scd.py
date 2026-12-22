"""Checkpointed free-text S/C/D experiment on frozen 106-patient P1 test."""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_text_scd_dev import get_plan
from src.agent.fixed_text import run_fixed_text_patient
from src.agent.llm import LLMClient
from src.agent.notes import run_text_patient
from src.agent.protocol import load_protocol
from src.eval.harness import evaluate
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--notes-dir", type=Path, required=True)
    ap.add_argument("--truth", type=Path, default=ROOT / "results/p1_text_test_truth_742.json")
    ap.add_argument("--db", type=Path, default=ROOT / "results/text_main_ce8b789/terminology_only.sqlite")
    ap.add_argument("--protocols-dir", type=Path, default=ROOT / "protocols_text")
    ap.add_argument("--outdir", type=Path, default=ROOT / "results/narrative_main_70567a3")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--arms", nargs="+", default=["S", "C", "D"])
    args = ap.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    patients = sorted({r["patient_id"] for r in truth["records"]})
    protocols = {pid: load_protocol(args.protocols_dir / f"{pid}.json")
                 for pid in sorted({r["protocol_id"] for r in truth["records"]})}
    assert len(patients) == 106 and len(protocols) == 7 and len(truth["records"]) == 742
    db = Database(str(args.db))
    assert {t["name"] for t in db.schema()["tables"]} == {"terminology"}
    terminology = Terminology(db, load_synonyms(str(ROOT / "data/synonyms.json")))

    for arm in args.arms:
        if arm not in ("S", "C", "D"):
            raise ValueError(arm)
        path = args.outdir / f"{arm}.jsonl"
        done = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    done[(row["patient_id"], row["protocol_id"])] = row
        for proto_id, proto in protocols.items():
            plan = None
            if arm != "S":
                plan = get_plan(args.outdir / "plans" / f"{proto_id}.json", proto, terminology)
            pending = [pid for pid in patients if (pid, proto_id) not in done]
            if not pending:
                print(f"[skip] {arm} {proto_id} complete", flush=True)
                continue

            def one(patient_id: str) -> dict:
                start = time.monotonic()
                if arm == "S":
                    row = run_fixed_text_patient(patient_id, proto, args.notes_dir)
                    calls = 0
                else:
                    client = LLMClient()
                    row = run_text_patient(patient_id, proto_id, plan, args.notes_dir, client,
                                           as_of="2026-12-15", arm=arm, terminology=terminology)
                    calls = client.calls
                row["trace"]["model_calls"] = calls
                row["trace"]["seconds"] = round(time.monotonic() - start, 3)
                return row

            with path.open("a", encoding="utf-8") as target, ThreadPoolExecutor(max_workers=args.workers) as pool:
                jobs = {pool.submit(one, pid): pid for pid in pending}
                for i, future in enumerate(as_completed(jobs), 1):
                    row = future.result()
                    target.write(json.dumps(row, ensure_ascii=False) + "\n")
                    target.flush()
                    if i % 25 == 0 or i == len(pending):
                        print(f"[progress] {arm} {proto_id} {i}/{len(pending)}", flush=True)

    if set(args.arms) != {"S", "C", "D"}:
        return
    rows = []
    for arm in ("S", "C", "D"):
        rows.extend(json.loads(line) for line in (args.outdir / f"{arm}.jsonl").read_text(encoding="utf-8").splitlines() if line.strip())
    assert len(rows) == 742 * 3
    combined = args.outdir / "all_arms.jsonl"
    rows.sort(key=lambda r: (r["arm"], r["protocol_id"], r["patient_id"]))
    combined.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    metrics = evaluate(args.truth, combined, args.outdir / "cases.csv")
    oracle = {(r["patient_id"], r["protocol_id"]): r for r in truth["records"]}
    for arm in ("S", "C", "D"):
        arm_rows = [r for r in rows if r["arm"] == arm]
        criteria = [(c, oracle[(r["patient_id"], r["protocol_id"])]["criteria"][c["criterion_id"]])
                    for r in arm_rows for c in r["criteria"]]
        metrics[arm].update({
            "decision_counts": dict(Counter(r["decision"] for r in arm_rows)),
            "decision_match": sum(r["decision"] == (oracle[(r["patient_id"], r["protocol_id"])]["true_decision"]
                              if oracle[(r["patient_id"], r["protocol_id"])]["evidence_sufficient"] else "pending_review")
                              for r in arm_rows),
            "criteria_match": sum(c["status"] == want for c, want in criteria),
            "criteria_total": len(criteria),
            "model_calls": sum(r["trace"].get("model_calls", 0) for r in arm_rows),
            "truncated_criteria": sum(bool((c["coverage"].get("search_scope") or {}).get("truncated")) for c, _ in criteria),
            "supplemented_criteria": sum(bool((c["coverage"].get("search_scope") or {}).get("supplements")) for c, _ in criteria),
        })
    (args.outdir / "summary.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
