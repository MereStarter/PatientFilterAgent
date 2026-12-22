"""Check predictions against paired retrieval traces after generation."""
from collections import Counter, defaultdict
from pathlib import Path
import sys

from run_chart_stress import LEVELS, RESULT, V1, read, write
from scripts.run_conflict_gate_dev import expected, records
from scripts.analyze_chart_stress import export
from src.eval.harness import load_outputs


def main():
    labels = records(V1 / "ground_truth.json")
    group = {x["patient_id"]:x["scenario"] for x in read(V1/"conflicts.json")["cases"]}
    report = {}
    errors = []
    for level in sys.argv[1:] or LEVELS:
        folder = RESULT / level
        variants = defaultdict(dict)
        summary = Counter()
        changes = Counter()
        for row in load_outputs(folder / "outputs.jsonl"):
            key = row["patient_id"],row["protocol_id"]
            arm = row["arm"]
            assert row["trace"]["paired_shared_initial"]
            assert not row["trace"]["llm_extraction"]
            assert row["trace"]["gate"] == arm.startswith("D")
            assert row["trace"]["consistency_check"] == arm.endswith("+")
            variants[key][arm] = {
                "decision":row["decision"],
                "supplemented":bool(row["trace"]["supplements"]),
                "retrieval":row["trace"]["retrieval"],
                "positions":{c["criterion_id"]:{e["row_ref"] for e in c["evidence"]} for c in row["criteria"]},
                "statuses":{c["criterion_id"]:c["status"] for c in row["criteria"]},
            }
            if arm=="D+" and row["decision"]!=expected(labels[key]):
                reasons = []
                for c in row["criteria"]:
                    cid = c["criterion_id"]
                    if c["status"] != labels[key]["criteria"][cid]:
                        reasons.append(f"{cid} {c['status']} {c['reason']}")
                errors.append(dict(level=level,patient=key[0],protocol=key[1],scenario=group[key[0]],
                                   expected=expected(labels[key]),decision=row["decision"],
                                   wrong_criteria=" | ".join(reasons)))
        assert labels.keys() == variants.keys()
        for k,v in variants.items():
            summary["paired_cases"]+=1
            assert all(r["retrieval"]==v["C"]["retrieval"] for r in v.values())
            assert v["C"]["positions"]==v["C+"]["positions"]
            assert v["D"]["positions"]==v["D+"]["positions"]
            l, r = v["C+"],v["D+"]
            assert all(refs <= r["positions"][cid] for cid,refs in l["positions"].items())
            target = expected(labels[k])
            summary["expanded"] += r["supplemented"]
            if l["decision"]!=r["decision"] or l["statuses"]!=r["statuses"]:
                assert r["supplemented"] and l["positions"]!=r["positions"]
                summary["expanded_with_status_change"] += 1
            if l["decision"]!=r["decision"]:
                changes[group[k[0]]+" "+l["decision"]+" -> "+r["decision"]+" (expected "+target+")"]+=1
            if target=="pending_review" and r["decision"]!="pending_review":
                summary["missed_review_"+r["decision"]]+=1
        report[level] = dict(summary=summary,decision_changes=changes)
    print(report)
    write(RESULT/"trace_audit.json",report)
    if errors:
        export(RESULT/"Dplus_errors.csv",errors)


if __name__ == "__main__":
    main()
