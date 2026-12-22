"""Three nested, source-preserving stress tests of frozen text gates (106 patients)."""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_conflict_gate_test import (Database, Offline, Terminology, get_plan,
    initialize, load_protocol, load_synonyms, records, run_patient, score, sha)

RESULT = ROOT / "results/chart_stress_v2"
DATA = ROOT.parent / "P1_TEXT_CHART_STRESS_V2"
BASE = ROOT.parent / "P1_TEXT_CONFLICT_106"
V1 = ROOT / "results/p1_conflict_v1/test"
PRIOR = ROOT / "results/conflict_gate_test"
LEVELS = {"light": (3, False), "heavy": (12, False), "split": (12, True)}
SEED = "chart-stress-v2"
TITLES = ["Referral packet", "Previsit history", "Care coordination summary",
          "Chart review", "Transfer extract", "Problem reconciliation worksheet",
          "Continuity record", "Intake snapshot", "Outside records abstract",
          "Review queue attachment", "Handoff summary", "Shared chart extract"]
SOURCES = ["Carried forward from the chart. Verify against the primary record.",
           "Imported extract. Original service dates retained.",
           "Historical material only. No new exam or orders.",
           "Copied from prior documentation; not independently verified."]
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
HISTORY = re.compile(r"body weight|body height|heart rate|diastolic blood pressure", re.I)


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def write(p, x):
    p.write_text(json.dumps(x, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def digest(b):
    return hashlib.sha256(b).hexdigest()


def choose(pid):
    return int(digest(f"{SEED}:{pid}".encode())[:12], 16)


def create(level, data, out):
    count, split = LEVELS[level]
    source = read(BASE / "manifest.json")
    cases = {e["patient_id"]: e for e in read(V1 / "conflicts.json")["cases"]}
    by_patient = defaultdict(list)
    for n in source["notes"]:
        by_patient[n["patient_id"]].append(n)
    assert len(by_patient) == 106 and cases.keys() == by_patient.keys()
    counts = Counter()
    log = []
    manifest = {}
    for pid, notes in sorted(by_patient.items()):
        case, seed = cases[pid], choose(pid)
        original = {}
        lines = {}
        bmi, context = [], []
        for item in sorted(notes, key=lambda x: x["path"]):
            path = item["path"]
            buf = (BASE / path).read_bytes()
            assert digest(buf) == item["sha256"] and path.split("/")[1] == pid
            original[path] = buf
            for i, line in enumerate(buf.decode().splitlines(), 1):
                lines[path, i] = line
                day = DATE.search(line)
                if not day or day[0] > source["as_of"]:
                    continue
                if "body mass index" in line.lower() and "kg/m" in line.lower():
                    bmi.append((day[0], path, i))
                if HISTORY.search(line):
                    context.append((day[0], path, i))

        assertions = {a["role"]: a for a in case["added_assertions"]}
        copies = dict(original)
        moved = []
        if "competing_measurement" in assertions:
            # Assign the feed by stable hash, independent of values and outcomes.
            primary = case["base_evidence"][0]
            alt = assertions["competing_measurement"]
            anchor = primary if seed % 2 == 0 else alt
            role = "chart_bp" if anchor == primary else "external_bp"
            if split:
                path = alt["path"]
                assert path == primary["path"]
                tail = "".join(a["text"] for a in case["added_assertions"]).encode()
                assert original[path].endswith(tail)
                copies[path] = original[path][:-len(tail)]
                dest = f"notes/{pid}/external_{alt['date']}_vitals.txt"
                header = (f"Outside report for the acquisition in {Path(path).name}\n"
                          "Includes the reconciliation note.\n").encode()
                copies[dest] = header + tail
                assert copies[path] + copies[dest][len(header):] == original[path]
                moved.append({"source": path, "destination": dest, "bytes": len(tail)})
                counts["external_reports"] += 1
        elif "patient_report" in assertions:
            anchor, role = assertions["patient_report"], "patient_history"
        else:
            anchor, role = assertions["erroneous_diagnosis"], "historical_problem"
        counts[role] += 1
        assert lines[anchor["path"], anchor["line"]] == (anchor.get("quote") or anchor.get("text").strip())
        context.sort(reverse=True)
        # Copy intact source lines only. The issue date is not a new clinical event.
        for j in range(count):
            path = f"notes/{pid}/snapshot_{source['as_of']}_{j+1:02d}.txt"
            header = [TITLES[(seed+j) % len(TITLES)], SOURCES[(seed+j) % len(SOURCES)],
                      "Archived extract", ""]
            refs = [(anchor["path"], anchor["line"])]
            if bmi:
                refs.append(max(bmi)[1:])
            if context:
                refs.append(context[(seed + j) % len(context)][1:])
            quotes = [lines[r] for r in refs]
            if j % 2:
                quotes.reverse()
                refs.reverse()
            block = header + quotes
            copies[path] = ("\n".join(block) + "\n").encode()
            assert copies[path].decode().splitlines()[len(header):] == [lines[r] for r in refs]
            log.append({"patient_id": pid, "path": path, "role": role,
                        "sources": [{"source": p, "line": n, "dest_line": i}
                                    for i, (p, n) in enumerate(refs, len(header)+1)]})
            counts["quoted_lines"] += len(refs)
        if bmi:
            counts["patients_with_bmi_copies"] += 1
        counts["source_files"] += len(original)
        counts["snapshots"] += count
        for path, buf in copies.items():
            dest = data / path
            if not dest.parent.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if dest.read_bytes() != buf:
                    raise ValueError(f"Existing corpus differs at {path}")
            else:
                dest.write_bytes(buf)
            manifest[path] = digest(buf)
        if moved:
            log.append({"patient_id": pid, "relocated": moved})
    assert {p.relative_to(data).as_posix() for p in data.rglob("*.txt")} == manifest.keys()
    assert len(manifest) == 5996 + 106 * count + (40 if split else 0)
    assert all(sha(data / p) == h for p,h in manifest.items())
    if level != "light":
        prev = read(RESULT / ("light" if level == "heavy" else "heavy") / "manifest.json")
        changed = {p for p,h in prev.items() if manifest[p] != h}
        assert changed == {x["relocated"][0]["source"] for x in log if "relocated" in x}
    write(out / "manifest.json", manifest)
    write(out / "provenance.json", log)
    return dict(counts, documents=len(manifest), seed=SEED, manifest_sha256=sha(out / "manifest.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--levels", nargs="+", choices=list(LEVELS), default=list(LEVELS))
    args = parser.parse_args()
    prior = read(PRIOR / "summary.json")
    dbpath = ROOT.parent / "PatientFilterAgent_main_experiment/results/text_main_ce8b789/terminology_only.sqlite"
    def check_fixed():
        for f,h in prior["sha256"].items():
            if sha(ROOT / f) != h:
                raise RuntimeError(f"Changed frozen input: {f}")
        assert sha(dbpath) == prior["terminology_sha256"]
    check_fixed()
    db = Database(str(dbpath))
    assert db.query("SELECT name FROM sqlite_master WHERE type='table'")["rows"] == [["terminology"]]
    terms = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
    cache = ROOT / "results/optimized_ef0c9b7_qwen/plans"
    with patch("scripts.run_text_scd_dev.LLMClient", Offline):
        plans = {p.stem: get_plan(p, load_protocol(ROOT / "protocols_realistic" / p.name), terms)
                 for p in sorted(cache.glob("PROTO-*.json"))}
    assert len(plans) == 7
    with ProcessPoolExecutor(args.workers, initializer=initialize, initargs=(plans, terms)) as pool:
        for level in args.levels:
            folder, corpus = RESULT / level, DATA / level
            folder.mkdir(exist_ok=True, parents=True)
            version = create(level, corpus, folder)
            print(level, version, flush=True)
            rows = {a: {} for a in ("C","C+","D","D+")}
            patients = sorted(p.name for p in (corpus/"notes").iterdir() if p.is_dir())
            assert len(patients) == 106
            with (folder / "outputs.jsonl").open("w", encoding="utf8") as f:
                for i, batch in enumerate(pool.map(run_patient, [(corpus,p) for p in patients]), 1):
                    for out in batch:
                        assert out["trace"]["paired_shared_initial"] and not out["trace"]["llm_extraction"]
                        f.write(json.dumps(out,ensure_ascii=False) + "\n")
                        rows[out["arm"]][out["patient_id"],out["protocol_id"]] = {
                            "decision":out["decision"],
                            "criteria":{c["criterion_id"]:c["status"] for c in out["criteria"]}}
                    if i%25 == 0:
                        print(level,i,flush=True)
            report = score(folder, V1 / "ground_truth.json", records(ROOT / "data/p1_realistic/test_truth.json"), rows)
            check_fixed()
            report.update(dataset=version, sha256=prior["sha256"], model_calls=0,
                          generator_sha256=sha(Path(__file__)))
            write(folder / "summary.json", report)
            print(level,{a:(v["correct"],v["criteria_correct"]) for a,v in report["scores"].items()},flush=True)


if __name__ == "__main__":
    main()
