"""Run the frozen 2x2 conflict gate experiment on both 106-patient text corpora."""
import argparse
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_conflict_gate_dev import Offline, records, score
from scripts.run_text_scd_dev import get_plan
from src.agent.conflict_gate import run_variants
from src.agent.notes import list_note_patients
from src.agent.protocol import load_protocol
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


def initialize(plans, terminology):
    global PLANS, TERMS
    PLANS, TERMS = plans, terminology


def run_patient(job):
    corpus, patient = job
    return [out for protocol, plan in PLANS.items()
            for out in run_variants(patient, protocol, plan, corpus, Offline(), TERMS)]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT.parent /
                        "PatientFilterAgent_main_experiment/results/text_main_ce8b789/terminology_only.sqlite")
    parser.add_argument("--clean", type=Path, default=ROOT.parent / "P1_TEXT_MAIN_NARRATIVE_FULL_106")
    parser.add_argument("--conflict", type=Path, default=ROOT.parent / "P1_TEXT_CONFLICT_106")
    parser.add_argument("--out", type=Path, default=ROOT / "results/conflict_gate_test")
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    db = Database(str(args.db))
    if db.query("SELECT name FROM sqlite_master WHERE type='table'")["rows"] != [["terminology"]]:
        raise ValueError("Expected terminology-only DB")
    terms = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    cache = ROOT / "results/optimized_ef0c9b7_qwen/plans"
    paths = sorted(cache.glob("PROTO-*.json"))
    with patch("scripts.run_text_scd_dev.LLMClient", Offline):
        plans = {p.stem: get_plan(p, load_protocol(ROOT / "protocols_realistic" / p.name), terms) for p in paths}
    patients = sorted(list_note_patients(args.clean))
    if len(patients) != 106 or len(plans) != 7 or patients != sorted(list_note_patients(args.conflict)):
        raise ValueError("Expected 106 paired patients and 7 plans")
    clean_truth = ROOT / "data/p1_realistic/test_truth.json"
    conflict_truth = ROOT / "results/p1_conflict_v1/test/ground_truth.json"
    files = [ROOT / "src/agent" / f for f in ("notes.py", "conflict_gate.py", "logic_eval.py", "coverage.py")]
    files += paths + [clean_truth, conflict_truth, ROOT / "data/synonyms.json", Path(__file__).resolve()]
    hashes = {str(f.relative_to(ROOT)): sha(f) for f in files}
    report = {"patients": len(patients), "plans": len(plans), "model_calls": 0,
              "sha256": hashes, "terminology_sha256": sha(args.db)}
    args.out.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(args.workers, initializer=initialize, initargs=(plans, terms)) as pool:
        for name, corpus, truth in (("conflict", args.conflict, conflict_truth), ("clean", args.clean, clean_truth)):
            folder = args.out / name
            folder.mkdir(parents=True, exist_ok=True)
            rows = {a: {} for a in ("C", "D", "C+", "D+")}
            with (folder / "outputs.jsonl").open("w", encoding="utf8") as f:
                jobs = [(corpus, patient) for patient in patients]
                for i, batch in enumerate(pool.map(run_patient, jobs), 1):
                    for out in batch:
                        if out["trace"]["llm_extraction"]:
                            raise RuntimeError("Model extraction attempted")
                        f.write(json.dumps(out, ensure_ascii=False) + "\n")
                        rows[out["arm"]][out["patient_id"], out["protocol_id"]] = {
                            "decision": out["decision"],
                            "criteria": {r["criterion_id"]: r["status"] for r in out["criteria"]}}
                    if i % 20 == 0 or i == len(patients):
                        print(name, i, flush=True)
            report[name] = score(folder, truth, records(clean_truth), rows)
            print(name, {a: (v["correct"], v["criteria_correct"]) for a, v in report[name]["scores"].items()}, flush=True)
            if any(hashes[str(f.relative_to(ROOT))] != sha(f) for f in files):
                raise ValueError("Input file changed during run")
            (args.out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
