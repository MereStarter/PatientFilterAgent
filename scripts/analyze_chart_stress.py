"""Paired analysis of coverage with and without consistency checks."""
from collections import Counter, defaultdict
import csv
import random
import sys
from pathlib import Path

from run_chart_stress import PRIOR, V1, RESULT, LEVELS, ROOT, read, write
from scripts.run_conflict_gate_dev import expected, records
from src.eval.harness import load_outputs


def export(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def ci(deltas):
    # Cluster bootstrap. All seven protocol pairs stay with the patient.
    rng = random.Random(20261215)
    draws = sorted(sum(rng.choices(deltas, k=len(deltas))) for _ in range(10000))
    return [round(100 * draws[i] / (len(deltas)*7), 3) for i in (249,9749)]


def main():
    labels = records(V1 / "ground_truth.json")
    scenarios = {e["patient_id"]: e["scenario"] for e in read(V1 / "conflicts.json")["cases"]}
    roles = {e["patient_id"]:e["role"] for e in read(RESULT / "light/provenance.json")}
    assert len(scenarios) == len(roles) == 106 and len(labels) == 742
    levels = sys.argv[1:] or list(LEVELS)
    groups, changes, pairs = [], [], []
    prior = read(PRIOR / "summary.json")
    for name in ["v1"] + levels:
        folder = PRIOR / "conflict" if name == "v1" else RESULT / name
        summary = prior["conflict"] if name == "v1" else read(folder / "summary.json")
        if name != "v1":
            assert prior["sha256"] == summary["sha256"]
        stats = defaultdict(Counter)
        by_key = defaultdict(dict)
        for row in load_outputs(folder / "outputs.jsonl"):
            pid, protocol, arm = row["patient_id"], row["protocol_id"], row["arm"]
            key = pid, protocol
            truth = labels[key]
            target = expected(truth)
            decision = row["decision"]
            statuses = {r["criterion_id"]:r["status"] for r in row["criteria"]}
            assert statuses.keys() == truth["criteria"].keys() and arm not in by_key[key]
            by_key[key][arm] = decision, statuses
            split = "hard" if protocol.startswith("PROTO-HARD-") else "p1"
            for group in ("all",split,protocol,scenarios[pid],"feed_"+roles[pid]):
                s = stats[group,arm]
                s["n"] += 1
                s["correct"] += decision == target
                s["criteria"] += len(statuses)
                s["criteria_correct"] += sum(v == truth["criteria"][k] for k,v in statuses.items())
                s["missing"] += target == "pending_review"
                s["unsupported"] += target == "pending_review" and decision != target
                s["reviews"] += decision == "pending_review"
                s["extra_reviews"] += decision == "pending_review" and target != decision
                s["latent_eligible"] += truth["true_decision"] == "eligible"
                s["false_exclusions"] += truth["true_decision"] == "eligible" and decision == "ineligible"
                s["wrong_exclusion_sufficient"] += target == "eligible" and decision == "ineligible"
                s["wrong_inclusion_sufficient"] += target == "ineligible" and decision == "eligible"
                s["supplemented"] += bool(row["trace"]["supplements"])
                s["coverage_violation"] += any(c["status"] != "met" and not c["coverage"]["exhaustive"]
                                               for c in row["criteria"])
        assert labels.keys() == by_key.keys()
        for (group,arm),counts in sorted(stats.items()):
            if group == "all":
                check = summary["scores"][arm]
                for k in ("n","correct","criteria_correct","extra_reviews"):
                    assert check[k] == counts[k]
                assert check["nonexhaustive_negative_cases"] == counts["coverage_violation"]
                print(name,arm,counts["correct"],counts["criteria_correct"],counts["unsupported"],
                      counts["extra_reviews"],counts["coverage_violation"])
            groups.append(dict(level=name,group=group,arm=arm,**counts))
        for a,b in (("C","D"),("C+","D+"),("D","D+")):
            deltas = Counter()
            affected, better, worse, clause_patients = set(),set(),set(),set()
            fixed = lost = changed_clauses = 0
            for (pid,proto), arms in sorted(by_key.items()):
                target = expected(labels[pid,proto])
                left, l = arms[a]
                right, r = arms[b]
                gain = int(right == target) - int(left == target)
                deltas[pid] += gain
                diff = [f"{k} {v}->{r[k]}" for k,v in l.items() if r[k] != v]
                if diff:
                    clause_patients.add(pid)
                if left != right:
                    affected.add(pid)
                if gain == 1:
                    fixed += 1
                    better.add(pid)
                if gain == -1:
                    lost += 1
                    worse.add(pid)
                changed_clauses += len(diff)
                if left != right or diff:
                    changes.append(dict(level=name,comparison=f"{a}->{b}",patient=pid,protocol=proto,
                                        scenario=scenarios[pid],feed=roles[pid],expected=target,
                                        before=left,after=right,gain=gain,changed_clauses=" | ".join(diff)))
            assert len(deltas) == 106
            check = summary["paired"][f"{a}->{b}"]
            assert (fixed,lost,changed_clauses) == (check["fixed"],check["regressed"],check["criteria_changed"])
            low,high = ci(list(deltas.values()))
            pairs.append(dict(level=name,comparison=f"{a}->{b}",fixed=fixed,regressed=lost,
                              patients_changed=len(affected),patients_with_fixes=len(better),
                              patients_with_regressions=len(worse),criteria_changed=changed_clauses,
                              patients_with_criteria_changes=len(clause_patients),
                              delta_pp=round(100*(fixed-lost)/742,3),ci_low_pp=low,ci_high_pp=high))
    export(RESULT/"breakdown.csv",groups)
    export(RESULT/"paired_effects.csv",pairs)
    export(RESULT/"changes.csv",changes)


if __name__ == "__main__":
    main()
