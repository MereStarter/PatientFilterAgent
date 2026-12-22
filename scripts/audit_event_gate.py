"""Post-hoc check of linked evidence against held-out rendering provenance."""
import csv
from collections import Counter
from run_event_gate import OUT, STRESS, SETS, V1, read, write, load_outputs, records, key, expected
from scripts.analyze_chart_stress import ci


def check_links(level):
    # Reference labels and intervention metadata enter only in this offline evaluator.
    copied = {}
    relocated = {}
    for item in read(STRESS/level/"provenance.json"):
        for m in item.get("relocated", []):
            relocated[m["source"]] = m["destination"]
        for s in item.get("sources", []):
            copied[f"{item['path']}:L{s['dest_line']}"] = f"{s['source']}:L{s['line']}"
    expected_links, moved = set(), {}
    for c in read(V1/"conflicts.json")["cases"]:
        if c["scenario"] != "unresolved_same_measurement":
            continue
        original = c["base_evidence"][0]
        alt = next(x for x in c["added_assertions"] if x["role"]=="competing_measurement")
        primary = f"{original['path']}:L{original['line']}"
        report = f"{alt['path']}:L{alt['line']}"
        if alt["path"] in relocated:
            outside = relocated[alt["path"]]
            lines = (SETS[level][0]/outside).read_text(encoding="utf8").splitlines()
            moved[report] = f"{outside}:L{lines.index(alt['text'].strip())+1}"
        expected_links.add(tuple(sorted([primary,moved.get(report,report)])))
    expected_copies = {k:moved.get(v,v) for k,v in copied.items()}
    links, seen, duplicates = set(),set(),set()
    example = None
    for row in load_outputs(OUT/level/"outputs.jsonl"):
        if row["arm"] != "D++":
            continue
        for cid,detail in row["trace"]["event_audit"].items():
            for leaf in detail["leaves"].values():
                seen.update(leaf["sources"])
                for pair in leaf["duplicate_of"].items():
                    duplicates.add(pair)
                for e in leaf["events"]:
                    links.add(tuple(sorted(e["members"])))
                    if e["cross_file"] and leaf["duplicate_of"] and not example:
                        example = {"patient_id":row["patient_id"], "protocol_id":row["protocol_id"],
                                   "criterion_id":cid,"evidence":next(c["evidence"] for c in row["criteria"]
                                   if c["criterion_id"]==cid),"trace":detail}
    observed = {(k,v) for k,v in duplicates if k in expected_copies}
    comparable = {(k,v) for k,v in expected_copies.items() if k in seen and v in seen}
    if example:
        write(OUT/level/"example.json",example)
    return {"source_pairs":len(expected_links),"linked_pairs":len(links),
            "correct_pairs":len(links & expected_links),"unexpected_pairs":len(links - expected_links),
            "generated_snapshot_lines":len(copied),"retrieved_snapshot_lines":len(seen & set(copied)),
            "snapshot_pairs_with_both_retrieved":len(comparable),
            "correct_snapshot_mappings":len(comparable & observed),
            "incorrect_snapshot_mappings":len(observed - set(expected_copies.items())),
            "other_duplicate_links":len(duplicates-observed)}


def main():
    report = {}
    with (OUT/"summary.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["dataset","arm","correct","n","p1","hard","criteria_correct","criteria_total",
                         "missing","unsupported","unnecessary_reviews","review_rate","false_exclusion_rate",
                         "negative_coverage_violations","supplemented"])
        for level in SETS:
            folder = OUT/level
            summary = read(folder/"summary.json")
            report[level] = result = {}
            if level in ("light","heavy","split"):
                result["source_audit"] = check_links(level)
            for a,s in summary["scores"].items():
                writer.writerow([level,a,s["correct"],s["n"],s["p1_correct"],s["hard_correct"],
                                 s["criteria_correct"],s["criteria_total"],s["n_missing"],s["unsupported"],
                                 s["unnecessary_reviews"],s["review_rate"],s["false_exclusion_rate"],
                                 s["nonexhaustive_negative_cases"],s["trace_counts"]["supplemented"]])
            labels = records(SETS[level][1])
            if level in ("v1","light","heavy","split"):
                clean = records(SETS["clean"][1])
                added = {k for k in labels if expected(labels[k])=="pending_review" and clean[k]["evidence_sufficient"]}
                assert len(added)==146
                tally = Counter()
                totals = Counter()
                patients = Counter()
                with (folder/"paired.csv").open(encoding="utf8") as fh:
                    for r in csv.DictReader(fh):
                        if key(r) in added and r["decision"]=="pending_review":
                            tally[r["arm"]]+=1
                        if r["arm"] in ("C++","D++"):
                            patients[r["patient_id"]]+=int(r["decision"]==r["expected"])*(1 if r["arm"]=="D++" else -1)
                        totals[r["arm"]]+=1
                assert all(v==742 for v in totals.values()) and len(patients)==106
                result["added_reviews_found"]={a:tally[a] for a in totals}
                result["gate_delta_pp_ci95"]=ci(list(patients.values()))
    write(OUT/"verification.json",report)
    print(report)


if __name__=="__main__":
    main()
