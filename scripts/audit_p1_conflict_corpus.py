"""Verify the paired corpus and check coverage on copied medication histories."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import shutil
import sys

from build_p1_conflict_corpus import AS_OF, dump, fingerprint, load

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_text_scd_dev import get_plan
from src.agent.notes import load_patient_docs, retrieve_candidates, run_text_paired
from src.agent.protocol import load_protocol
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms


def key(row):
    return row["patient_id"], row["protocol_id"]


def verify(source: Path, clean_truth: Path, variant: Path, audit: Path):
    manifest = load(source / "manifest.json")
    changed_manifest = load(variant / "manifest.json")
    events = load(audit / "conflicts.json")
    baseline = {key(r): r for r in load(clean_truth)["records"]}
    gold = {key(r): r for r in load(audit / "ground_truth.json")["records"]}
    assert baseline.keys() == gold.keys()
    assert fingerprint((source / "manifest.json").read_bytes()) == changed_manifest["base_manifest_sha256"]
    docs = {r["path"]: r for r in manifest["notes"]}
    variant_docs = {r["path"]: r for r in changed_manifest["notes"]}
    assert docs.keys() == variant_docs.keys()
    disk_files = {f.relative_to(variant).as_posix() for f in variant.rglob("*.txt")}
    assert docs.keys() == disk_files
    assert not any((variant / f).exists() for f in ("ground_truth.json", "conflicts.json"))
    patches = defaultdict(list)
    expected_changes = {}
    patients = set()
    for case in events["cases"]:
        pid = case["patient_id"]
        assert pid not in patients
        patients.add(pid)
        for assertion in case["added_assertions"]:
            path = assertion["path"]
            assert docs[path]["patient_id"] == pid
            assert assertion["date"] <= AS_OF.isoformat()
            patches[path].append(assertion)
        for ref in case["base_evidence"]:
            path = ref["path"]
            assert docs[path]["patient_id"] == pid
            assert (source / path).read_text(encoding="utf-8").splitlines()[ref["line"] - 1] == ref["quote"]
        for change in case["criterion_changes"]:
            k = pid, change["protocol_id"], change["criterion_id"]
            assert k not in expected_changes
            expected_changes[k] = change["before"], change["after"]
    assert patients == {k[0] for k in baseline}
    for path, item in docs.items():
        clean = (source / path).read_bytes()
        dirty = (variant / path).read_bytes()
        assert item["sha256"] == fingerprint(clean)
        assert variant_docs[path]["sha256"] == fingerprint(dirty)
        assert dirty == clean + "".join(x["text"] for x in patches.get(path, ())).encode("utf-8")
        if path in patches:
            lines = dirty.decode("utf-8").splitlines()
            for assertion in patches[path]:
                assert lines[assertion["line"] - 1] == assertion["text"].strip()
    actual_changes = {}
    for k, old in baseline.items():
        new = gold[k]
        assert old["true_decision"] == new["true_decision"]
        assert new["evidence_sufficient"] == ("insufficient" not in new["criteria"].values())
        assert old["criteria"].keys() == new["criteria"].keys()
        for cid, before in old["criteria"].items():
            after = new["criteria"][cid]
            if before != after:
                actual_changes[(*k, cid)] = before, after
    assert actual_changes == expected_changes
    assert all(after == "insufficient" for _, after in actual_changes.values())
    return events, gold, {"verified_documents": len(docs), "verified_patients": len(patients),
                          "verified_label_changes": len(actual_changes)}


class ModelRequired(RuntimeError):
    pass


class NoModel:
    model = "offline-probe"
    usage = {"prompt": 0, "completion": 0}

    def chat_json(self, *_args, **_kwargs):
        raise ModelRequired("this pair requires extraction via a model")


def probe_setup(plans, database):
    protocol_id = "PROTO-HARD-METABOLIC-R1"
    protocol = load_protocol(ROOT / "protocols_realistic" / f"{protocol_id}.json")
    path = plans / f"{protocol_id}.json"
    cached = load(path)
    assert cached["protocol_id"] == protocol_id and cached["mode"] == "notes"
    os.environ["LLM_MODEL"] = cached["model"]
    db = Database(str(database))
    assert {t["name"] for t in db.schema()["tables"]} == {"terminology"}
    terminology = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    plan = get_plan(path, protocol, terminology)
    chosen = next(p for p in plan.plans if p.criterion.criterion_id == "EXC-02")
    assert len(chosen.leaves) == 1
    return protocol_id, cached["model"], terminology, plan, chosen.leaves[0]


def coverage_probe(variant, events, gold, plans, database):
    protocol_id, model, terminology, plan, leaf = probe_setup(plans, database)
    rows = []
    for case in events["cases"]:
        if case["scenario"] != "copied_patient_denial":
            continue
        pid = case["patient_id"]
        docs = load_patient_docs(variant, pid)
        retrieval, _ = retrieve_candidates([leaf], docs, AS_OF.isoformat(), terminology)
        retr = retrieval[leaf.leaf_id]
        ref = case["base_evidence"][0]
        coordinate = ref["path"], ref["line"]
        shown = {(doc.path, line) for doc, line, *_ in retr.shown}
        matched = {(doc.path, line) for doc, line, *_ in retr.matched}
        result = {"patient_id": pid, "protocol_id": protocol_id, "criterion_id": "EXC-02",
                  "gold_status": gold[pid, protocol_id]["criteria"]["EXC-02"],
                  "truncated": retr.truncated, "initial_candidates": len(shown), "full_candidates": len(matched),
                  "source_order_initial": coordinate in shown, "source_order_full": coordinate in matched}
        try:
            c, d = run_text_paired(pid, protocol_id, plan, variant, NoModel(), AS_OF.isoformat(), terminology)
        except ModelRequired:
            result["model_required"] = True
        else:
            result["model_required"] = False
            for arm, output in (("C", c), ("D", d)):
                criterion = next(x for x in output["criteria"] if x["criterion_id"] == "EXC-02")
                result[arm] = {
                    "criterion_status": criterion["status"], "decision": output["decision"],
                    "source_order_cited": any(e["row_ref"] == f"{coordinate[0]}:L{coordinate[1]}"
                                              for e in criterion["evidence"]),
                }
        rows.append(result)
    counts = Counter()
    for row in rows:
        counts["pairs"] += 1
        counts["truncated"] += row["truncated"]
        counts["source_order_initial"] += row["source_order_initial"]
        counts["source_order_full"] += row["source_order_full"]
        counts["offline_pairs"] += not row["model_required"]
        if not row["model_required"]:
            for arm in ("C", "D"):
                counts[f"{arm}_criterion_correct"] += row[arm]["criterion_status"] == row["gold_status"]
                counts[f"{arm}_source_order_cited"] += row[arm]["source_order_cited"]
            counts["decision_changes"] += row["C"]["decision"] != row["D"]["decision"]
            counts["criterion_changes"] += row["C"]["criterion_status"] != row["D"]["criterion_status"]
    return {"cached_plan_model": model, "summary": dict(counts), "cases": rows}


def positive_control(source, events, gold, plans, database, destination):
    """Development-only stress control with repeated expired medication orders."""
    assert events["summary"]["split"] == "development"
    protocol_id, model, terminology, plan, leaf = probe_setup(plans, database)
    for case in events["cases"]:
        pid = case["patient_id"]
        record = gold[pid, protocol_id]
        if (case["scenario"] == "copied_patient_denial" and record["evidence_sufficient"]
                and record["criteria"] == {"INC-01": "met", "INC-02": "met", "EXC-01": "not_met", "EXC-02": "met"}):
            break
    else:
        raise ValueError("No suitable development case for the positive control")
    if destination.exists() or destination.resolve() == source.resolve():
        raise FileExistsError("Use a new positive-control directory")
    for kind in ("notes", "registration"):
        patient_dir = source / kind / pid
        if patient_dir.exists():
            shutil.copytree(patient_dir, destination / kind / pid)
    last = max((destination / "notes" / pid).glob("*.txt"))
    # These are duplicated imports of a separate expired course. The date of
    # each import is later than the active chart order, so the cap can hide it.
    day = case["added_assertions"][0]["date"]
    injected = [
        f"{day} — Pharmacy migration copy {i:02d}. Medication: lisinopril 5 MG Oral Tablet. "
        "Historical course started 2023-05-11. Stop date 2023-06-08. Duplicate imported order."
        for i in range(1, 33)
    ]
    with last.open("a", encoding="utf-8") as f:
        f.write("\n" + "\n".join(injected) + "\n")
    docs = load_patient_docs(destination, pid)
    retr = retrieve_candidates([leaf], docs, AS_OF.isoformat(), terminology)[0][leaf.leaf_id]
    ref = case["base_evidence"][0]
    order_ref = f"{ref['path']}:L{ref['line']}"
    c, d = run_text_paired(pid, protocol_id, plan, destination, NoModel(), AS_OF.isoformat(), terminology)
    snapshot = {"split": "development", "patient_id": pid, "protocol_id": protocol_id,
                "cached_plan_model": model, "true_decision": record["true_decision"],
                "gold_status": record["criteria"]["EXC-02"], "source_order_ref": order_ref,
                "initial_candidates": len(retr.shown), "full_candidates": len(retr.matched),
                "copied_expired_course_rows": len(injected)}
    for arm, row in (("C", c), ("D", d)):
        criterion = next(x for x in row["criteria"] if x["criterion_id"] == "EXC-02")
        snapshot[arm] = {"status": criterion["status"], "decision": row["decision"],
                         "source_order_cited": any(e["row_ref"] == order_ref for e in criterion["evidence"])}
    dump(destination / "result.json", snapshot)
    return snapshot


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("source", "clean-truth", "variant", "audit"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    parser.add_argument("--plans", type=Path)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--positive-control-out", type=Path)
    args = parser.parse_args()
    if bool(args.plans) != bool(args.db):
        parser.error("--plans and --db must be supplied together")
    if args.positive_control_out and not args.plans:
        parser.error("--positive-control-out requires --plans and --db")
    events, gold, verified = verify(args.source, args.clean_truth, args.variant, args.audit)
    dump(args.audit / "verification.json", verified)
    if args.plans:
        probe = coverage_probe(args.variant, events, gold, args.plans, args.db)
        dump(args.audit / "coverage_probe.json", probe)
        verified["coverage_probe"] = probe["summary"]
    if args.positive_control_out:
        verified["positive_control"] = positive_control(args.source, events, gold, args.plans,
                                                        args.db, args.positive_control_out)
    print(json.dumps(verified, ensure_ascii=False))
