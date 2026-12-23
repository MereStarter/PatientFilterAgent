"""Reproduce report Table A10 from the frozen 106-patient cohort (stdlib only)."""
from collections import Counter, defaultdict
import csv
from fractions import Fraction
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "results/one_shot_r1/original_106"
LEVELS = ("clean", "v1", "light", "heavy", "split")
LABELS = {"eligible", "ineligible", "pending_review"}


def exact_p(differences):
    """Two-sided patient-block permutation test using counts of signed sums."""
    distribution = Counter({0: 1})
    for delta in differences:
        if not delta:
            continue  # swapping a tie duplicates every count equally
        updated = Counter()
        for score, count in distribution.items():
            updated[score + delta] += count
            updated[score - delta] += count
        distribution = updated
    observed = abs(sum(differences))
    extreme = sum(n for s, n in distribution.items() if abs(s) >= observed)
    return Fraction(extreme, sum(distribution.values()))


def holm(values):
    adjusted = [None] * len(values)
    running = Fraction(0)
    for i, index in enumerate(sorted(range(len(values)), key=values.__getitem__)):
        running = max(running, values[index] * (len(values) - i))
        adjusted[index] = min(Fraction(1), running)
    return adjusted


def compute(path):
    groups = defaultdict(dict)
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            group = groups[r["level"]]
            key = r["patient"], r["protocol"]
            if not all(key) or key in group or r["expected"] not in LABELS:
                raise ValueError(f"Invalid or duplicate pair: {key}")
            if any(r[a] not in LABELS for a in ("D++", "C++", "L")):
                raise ValueError(f"Missing or unexpected prediction: {key}")
            group[key] = r
    if set(groups) != set(LEVELS):
        raise ValueError("Expected the five original conditions")
    patients, protocols = map(set, zip(*groups["clean"]))
    if len(patients) != 106 or len(protocols) != 7:
        raise ValueError("Expected 106 patients and seven protocols")
    keys = {(p, k) for p in patients for k in protocols}
    rows = []
    for level in LEVELS:
        group = groups[level]
        if group.keys() != keys:
            raise ValueError(f"Incomplete or different cohort in {level}")
        for ref in ("L", "C++"):
            diffs = Counter()
            for (patient, _), r in group.items():
                diffs[patient] += (r["D++"] == r["expected"]) - (r[ref] == r["expected"])
            d = list(diffs.values())
            rows.append(dict(level=level, comparison=f"D++ vs {ref}", pairs=len(group),
                             patients=len(d), improved=sum(x > 0 for x in d),
                             tied=d.count(0), worsened=sum(x < 0 for x in d),
                             net_correct=sum(d), delta_pp=100 * sum(d) / len(group),
                             p_raw=exact_p(d)))
    for row, adj in zip(rows, holm([r["p_raw"] for r in rows])):
        row["p_raw"] = float(row["p_raw"])
        row["p_holm"] = float(adj)
    return rows


if __name__ == "__main__":
    results = compute(DATA / "paired.csv")
    target = DATA / "paired_significance.csv"
    with target.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=results[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    print(f"Wrote {len(results)} comparisons to {target}")
