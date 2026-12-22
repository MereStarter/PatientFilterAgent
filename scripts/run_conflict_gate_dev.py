"""Offline paired development experiment. No patient database or model endpoint."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_text_scd_dev import get_plan
from src.agent.conflict_gate import run_variants
from src.agent.notes import list_note_patients
from src.agent.protocol import load_protocol
from src.eval.harness import evaluate
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


class Offline:
    model = "qwen3.8-flash"
    usage = {}
    calls = 0

    def chat_json(self, *args, **kwargs):
        raise RuntimeError("Offline experiment cannot use LLM fallback")

    chat = chat_json


def records(path):
    return {(r["patient_id"], r["protocol_id"]): r
            for r in json.loads(path.read_text(encoding="utf8"))["records"]}


def expected(r):
    return r["true_decision"] if r["evidence_sufficient"] else "pending_review"


def score(outdir, truth, clean, rows):
    scores = evaluate(truth, outdir / "outputs.jsonl", outdir / "paired.csv")
    labels = records(truth)
    added = {k for k, r in labels.items() if not r["evidence_sufficient"] and clean[k]["evidence_sufficient"]}
    for arm, s in scores.items():
        pred = rows[arm]
        s.update(
            correct=sum(pred[k]["decision"] == expected(r) for k, r in labels.items()),
            criteria_total=sum(len(r["criteria"]) for r in labels.values()),
            criteria_correct=sum(pred[k]["criteria"][cid] == v for k, r in labels.items()
                                 for cid, v in r["criteria"].items()),
            necessary_reviews_found=sum(pred[k]["decision"] == "pending_review"
                                        for k, r in labels.items() if not r["evidence_sufficient"]),
            extra_reviews=sum(pred[k]["decision"] == "pending_review"
                              for k, r in labels.items() if r["evidence_sufficient"]),
            added_reviews=len(added),
            added_reviews_found=sum(pred[k]["decision"] == "pending_review" for k in added),
            sufficient_correct=sum(pred[k]["decision"] == r["true_decision"]
                                   for k, r in labels.items() if r["evidence_sufficient"]),
            split={},
        )
        for name, hard in (("p1", False), ("hard", True)):
            keys = [k for k in pred if k[1].startswith("PROTO-HARD-") == hard]
            s["split"][name] = [sum(pred[k]["decision"] == expected(labels[k]) for k in keys), len(keys)]
    deltas = {}
    for a, b in [("C", "D"), ("C", "C+"), ("D", "D+"), ("C+", "D+")]:
        changed = [k for k in labels if rows[a][k]["decision"] != rows[b][k]["decision"]]
        deltas[f"{a}->{b}"] = {
            "changed": len(changed),
            "patients_changed": len({k[0] for k in changed}),
            "fixed": sum(rows[b][k]["decision"] == expected(labels[k]) for k in changed),
            "regressed": sum(rows[a][k]["decision"] == expected(labels[k]) for k in changed),
            "criteria_changed": sum(rows[a][k]["criteria"][cid] != rows[b][k]["criteria"][cid]
                                    for k, r in labels.items() for cid in r["criteria"]),
        }
    return {"scores": scores, "paired": deltas}


def main():
    prev = ROOT.parent / "PatientFilterAgent_main_experiment/results"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", type=Path, default=prev / "p1_narrative_full_dev")
    parser.add_argument("--conflict", type=Path, default=ROOT.parent / "P1_TEXT_CONFLICT_DEV_20")
    parser.add_argument("--db", type=Path, default=prev / "text_main_ce8b789/terminology_only.sqlite")
    parser.add_argument("--out", type=Path, default=ROOT / "results/conflict_gate_dev")
    args = parser.parse_args()
    db = Database(str(args.db))
    if {r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")["rows"]} != {"terminology"}:
        raise ValueError("Expected terminology-only DB")
    terminology = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    cache = ROOT / "results/optimized_ef0c9b7_qwen/plans"
    with patch("scripts.run_text_scd_dev.LLMClient", Offline):
        plans = {p.stem: get_plan(p, load_protocol(ROOT / "protocols_realistic" / p.name), terminology)
                 for p in sorted(cache.glob("PROTO-*.json"))}
    patients = sorted(list_note_patients(args.clean))
    if len(patients) != 20 or len(plans) != 7 or patients != sorted(list_note_patients(args.conflict)):
        raise ValueError("Expected the same 20 development patients and 7 plans")
    clean_truth = ROOT / "data/p1_realistic/development_truth.json"
    conflict_truth = ROOT / "results/p1_conflict_v1/development/ground_truth.json"
    report = {"patients": len(patients), "plans": len(plans), "model_calls": 0}
    for name, corpus, truth in (("conflict", args.conflict, conflict_truth), ("clean", args.clean, clean_truth)):
        folder = args.out / name
        folder.mkdir(parents=True, exist_ok=True)
        rows = {a: {} for a in ("C", "D", "C+", "D+")}
        with (folder / "outputs.jsonl").open("w", encoding="utf8") as f:
            for patient in patients:
                for protocol, plan in plans.items():
                    for out in run_variants(patient, protocol, plan, corpus, Offline(), terminology):
                        f.write(json.dumps(out, ensure_ascii=False) + "\n")
                        rows[out["arm"]][patient, protocol] = {
                            "decision": out["decision"],
                            "criteria": {r["criterion_id"]: r["status"] for r in out["criteria"]}}
        report[name] = score(folder, truth, records(clean_truth), rows)
        print(name, {a: (v["correct"], v["criteria_correct"]) for a, v in report[name]["scores"].items()}, flush=True)
    (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
