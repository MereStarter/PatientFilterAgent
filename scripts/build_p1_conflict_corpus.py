"""Build paired synthetic chart conflicts without changing source events."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from build_realistic_truth import AS_OF, WINDOW_12M, WINDOW_90D, recent_two_distinct

SEED = "P1-R1-conflict-v1"
MED_TARGETS = {
    "PROTO-TRIAL-HEALTHY-R1": ("EXC-02",),
    "PROTO-TRIAL-HTN-R1": ("INC-04",),
    "PROTO-HARD-METABOLIC-R1": ("EXC-02",),
}
DX_TARGETS = {
    "PROTO-TRIAL-HEALTHY-R1": ("EXC-01",),
    "PROTO-TRIAL-HTN-R1": ("INC-02",),
    "PROTO-TRIAL-OBESITY-R1": ("INC-02",),
    "PROTO-HARD-METABOLIC-R1": ("EXC-01",),
}
SPLIT_SIZES = {"test": (106, 5996, 40, 10), "development": (20, 1296, 10, 1)}


def fingerprint(data: bytes) -> str:
    return sha256(data).hexdigest()


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ranking(pid: str) -> str:
    return fingerprint(f"{SEED}:{pid}".encode())


def bp_rule_values(rows, bmi: float | None) -> dict:
    latest = rows[0][3]
    two = recent_two_distinct(rows)
    mean = (two[0][3] + two[1][3]) / 2 if len(two) == 2 else None
    return {
        "PROTO-TRIAL-HEALTHY-R1": {"INC-02": 90 <= latest < 140},
        "PROTO-TRIAL-OBESITY-R1": {"EXC-01": latest >= 160},
        "PROTO-TRIAL-HTN-R1": {"INC-03": mean is not None and 130 <= mean < 180,
                               "EXC-01": latest >= 180},
        "PROTO-HARD-BP-TREND-R1": {"INC-02": mean is not None and 130 <= mean < 160,
                                 "EXC-01": any(row[0][:10] >= WINDOW_90D and row[3] >= 180 for row in rows)},
        "PROTO-HARD-METABOLIC-R1": {"INC-02": bmi is not None and bmi >= 27 and latest < 150},
    }


def patient_options(db, pid, visits, source_spans):
    meds = db.execute(
        """SELECT medication_id, start, stop FROM medications
           WHERE patient_id=? AND lower(description) LIKE '%lisinopril%'
             AND substr(start,1,10)<=?
           ORDER BY start DESC, medication_id DESC""",
        (pid, AS_OF.isoformat()),
    ).fetchall()
    med = next((span for mid, _, _ in meds
                if (span := source_spans.get(f"medications.medication_id={mid}")) is not None), None)
    rows = db.execute(
        """SELECT date, observation_id, value, value_numeric FROM observations
           WHERE patient_id=? AND code='8480-6' AND units='mm[Hg]' AND value_numeric IS NOT NULL
             AND substr(date,1,10) BETWEEN ? AND ? ORDER BY date DESC, observation_id DESC""",
        (pid, WINDOW_12M, AS_OF.isoformat()),
    ).fetchall()
    bp = None
    if rows and 100 <= rows[0][3] < 140:
        day = rows[0][0][:10]
        if sum(row[0][:10] == day for row in rows) == 1:
            bp = source_spans.get(f"observations.observation_id={rows[0][1]}")
    htn = bool(db.execute(
        """SELECT 1 FROM conditions WHERE patient_id=? AND code='59621000'
           AND substr(start,1,10)<=? LIMIT 1""", (pid, AS_OF.isoformat()),
    ).fetchone())
    return {"med": med, "bp": bp, "rows": rows, "htn": htn, "visits": visits}


def prior_bmi(db, pid):
    r = db.execute(
        """SELECT value_numeric FROM observations WHERE patient_id=? AND code='39156-5'
           AND units='kg/m2' AND value_numeric IS NOT NULL AND substr(date,1,10) BETWEEN ? AND ?
           ORDER BY date DESC, observation_id DESC LIMIT 1""",
        (pid, WINDOW_12M, AS_OF.isoformat()),
    ).fetchone()
    return r[0] if r else None


def build(source: Path, clean_truth: Path, db_path: Path, corpus: Path, audit: Path):
    manifest_path = source / "manifest.json"
    manifest = load(manifest_path)
    split = manifest["split"]
    n_patients, n_docs, bp_quota, stress_quota = SPLIT_SIZES[split]
    assert manifest["version"] == "p1-narrative-full-v1"
    assert manifest["as_of"] == AS_OF.isoformat()
    assert manifest["document_count"] == len(manifest["notes"]) == n_docs
    if fingerprint(db_path.read_bytes()) != manifest["source_db_sha256"]:
        raise ValueError("Visible EHR differs from the corpus manifest")
    if corpus.resolve() == audit.resolve() or corpus.resolve() in audit.resolve().parents:
        raise ValueError("Keep evaluator files outside the Agent corpus")
    if corpus.exists() or audit.exists():
        raise FileExistsError("Use new corpus and evaluation directories")

    truth = load(clean_truth)
    gold = {(r["patient_id"], r["protocol_id"]): r for r in truth["records"]}
    assert len(gold) == len(truth["records"]) == n_patients * 7
    assert len({r["protocol_id"] for r in gold.values()}) == 7
    provenance = load(source / "provenance.json")
    original = {}
    indexed_spans = {}
    visits = defaultdict(list)
    for note in manifest["notes"]:
        relative = Path(note["path"])
        assert not relative.is_absolute() and ".." not in relative.parts
        assert note["date"] <= AS_OF.isoformat() and relative.suffix == ".txt"
        data = (source / relative).read_bytes()
        assert fingerprint(data) == note["sha256"]
        original[note["path"]] = data.decode("utf-8")
        if note["kind"] == "visit_record":
            visits[note["patient_id"]].append(note)
        for span in provenance[note["note_id"]]["spans"]:
            start, end = span["start"], span["end"]
            for row in span["source_rows"]:
                if row.startswith(("medications.", "observations.")):
                    assert row not in indexed_spans
                    indexed_spans[row] = {**note, "row": row, "start": start, "end": end}
    assert len(original) == n_docs and set(visits) == {k[0] for k in gold}
    for entries in visits.values():
        entries.sort(key=lambda x: (x["date"], x["path"]))
    pids = sorted(visits, key=ranking)
    db = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    options = {pid: patient_options(db, pid, visits[pid], indexed_spans) for pid in pids}
    med_ids = [pid for pid in pids if options[pid]["med"]]
    stress_ids = set(sorted(med_ids, key=lambda p: (-len(visits[p]), ranking(p)))[:stress_quota])
    bp_ids = set(sorted((pid for pid in pids if pid not in med_ids and options[pid]["bp"]),
                        key=lambda p: (not options[p]["htn"], len(visits[p]) > 1, ranking(p)))[:bp_quota])
    assert len(bp_ids) == bp_quota and len(stress_ids) == stress_quota
    appends = defaultdict(list)
    cases = []
    changed = set()

    def source_ref(span):
        text = original[span["path"]].replace("\r\n", "\n")
        line = text.count("\n", 0, span["start"]) + 1
        return {"path": span["path"], "line": line, "source_row": span["row"],
                "quote": text[span["start"]:span["end"]]}

    def add(note, text, role):
        path = note["path"]
        extra = "".join(x["text"] for x in appends[path])
        base = original[path] + extra
        assertion = {"path": path, "line": base.count("\n") + 2, "date": note["date"],
                     "role": role, "text": f"\n{text}\n"}
        appends[path].append(assertion)
        return assertion

    for pid in pids:
        opt = options[pid]
        first, last = opt["visits"][0], opt["visits"][-1]
        case = {"patient_id": pid, "base_evidence": [], "added_assertions": [],
                "criterion_changes": []}
        if pid in med_ids:
            case.update(scenario="copied_patient_denial" if pid in stress_ids else "patient_denial_vs_order",
                        resolution="resolve_prescription_from_chart", targets=MED_TARGETS)
            case["base_evidence"].append(source_ref(opt["med"]))
            denial = f'{last["date"]} — Patient medication history: "I have never been prescribed lisinopril and have never taken it."'
            denial += " Patient statement only. No new prescription in this entry."
            case["added_assertions"].append(add(last, denial, "patient_report"))
            if pid in stress_ids:
                for i in range(1, 33):
                    copied = f'{last["date"]} — Imported medication reconciliation, copy {i:02d}: '
                    copied += 'patient reports no prior lisinopril prescription or use. Copied patient history, not a prescription order.'
                    case["added_assertions"].append(add(last, copied, "copied_patient_report"))
        elif pid in bp_ids:
            case.update(scenario="unresolved_same_measurement", resolution="pending_review_if_material")
            bp = opt["bp"]
            case["base_evidence"].append(source_ref(bp))
            observed = opt["rows"]
            day, oid, _, clean_value = observed[0]
            alternative = 182 + int(ranking(pid)[:4], 16) % 8
            text = f"{day[:10]} — Outside vitals interface, same cuff acquisition as the chart entry: Systolic Blood Pressure: {alternative} mm[Hg]."
            case["added_assertions"].append(add(bp, text, "competing_measurement"))
            note = f"{bp['date']} — Records review: two interfaces reported different systolic values for the same acquisition. No repeat reading or signed reconciliation is available."
            case["added_assertions"].append(add(bp, note, "unresolved_reconciliation"))
            case["values_mmHg"] = {"source": clean_value, "conflicting": alternative}
            bmi = prior_bmi(db, pid)
            clean = bp_rule_values(observed, bmi)
            alternate = bp_rule_values([(day, oid, str(alternative), alternative), *observed[1:]], bmi)
            case["targets"] = {protocol: list(clauses) for protocol, clauses in clean.items()}
            for protocol, clauses in clean.items():
                record = gold[pid, protocol]
                for cid, original_value in clauses.items():
                    before = record["criteria"][cid]
                    if before == "insufficient":
                        continue
                    assert before == ("met" if original_value else "not_met"), (pid, protocol, cid)
                    if original_value != alternate[protocol][cid]:
                        record["criteria"][cid] = "insufficient"
                        record["evidence_sufficient"] = False
                        detail = f"{cid}: 同次收缩压测量存在未核实的冲突值"
                        record["missing_reason"] = "；".join(filter(None, (record["missing_reason"], detail)))
                        case["criterion_changes"].append({"protocol_id": protocol, "criterion_id": cid,
                                                          "before": before, "after": "insufficient"})
                        changed.add((pid, protocol))
        else:
            case.update(scenario="retracted_diagnosis", resolution="void_only_referenced_entry",
                        targets=DX_TARGETS, independent_confirmed_hypertension=opt["htn"])
            provisional = f"{first['date']} — Imported problem list: Diagnosis entered: Essential hypertension (disorder). Entry reference HX-A."
            correction = f"{last['date']} — Signed chart correction: diagnosis HX-A (Essential hypertension (disorder)) was entered on the wrong chart and is void. This correction applies to HX-A only."
            case["added_assertions"].append(add(first, provisional, "erroneous_diagnosis"))
            case["added_assertions"].append(add(last, correction, "signed_retraction"))
        cases.append(case)
    db.close()

    corpus.mkdir(parents=True)
    audit.mkdir(parents=True)
    output_manifest = deepcopy(manifest)
    output_manifest.update(version=SEED, rendering="append-only synthetic conflict variant",
                           base_manifest_sha256=fingerprint(manifest_path.read_bytes()))
    for item in output_manifest["notes"]:
        path = item["path"]
        added = appends.get(path, [])
        clean = original[path]
        rendered = clean + "".join(entry["text"] for entry in added)
        dest = corpus / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(rendered.encode("utf-8"))
        item["sha256"] = fingerprint(rendered.encode("utf-8"))
        if added:
            item["base_sha256"] = fingerprint(clean.encode("utf-8"))
    dump(corpus / "manifest.json", output_manifest)
    # The appended assertions are evaluable study interventions, never source rows.
    summary = {"version": SEED, "split": split, "patients": n_patients, "documents": n_docs,
               "documents_by_kind": dict(Counter(r["kind"] for r in manifest["notes"])),
               "scenario_counts": dict(Counter(c["scenario"] for c in cases)),
               "modified_documents": len(appends), "added_assertions": sum(map(len, appends.values())),
               "truth_records": len(gold), "protocol_cases_with_changed_criteria": len(changed),
               "additional_pending_cases": sum(load_record["evidence_sufficient"] and not gold[load_record["patient_id"], load_record["protocol_id"]]["evidence_sufficient"]
                                               for load_record in load(clean_truth)["records"]),
               "criterion_changes": sum(len(c["criterion_changes"]) for c in cases)}
    truth.update(version=SEED)
    dump(audit / "ground_truth.json", truth)
    dump(audit / "conflicts.json", {"summary": summary, "cases": cases})
    dump(audit / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("source", "truth", "visible-db", "outdir", "audit-dir"):
        parser.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.truth, args.visible_db, args.outdir, args.audit_dir),
                     ensure_ascii=False, indent=2))
