"""Run paired C+/D+ versus C++/D++ with frozen plans and offline extraction."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from pathlib import Path

from run_chart_stress import ROOT, DATA, RESULT as STRESS, PRIOR, V1, read, write
from run_conflict_gate_test import (Database, Offline, Terminology, get_plan, load_protocol,
                                    load_synonyms, records, sha, patch)
from scripts.run_conflict_gate_dev import expected
from src.agent.event_gate import run_event_paired
from src.agent.notes import list_note_patients, load_patient_docs
from src.eval.harness import evaluate, load_outputs

OUT = ROOT/"results/event_gate_v3"
OLD = ROOT.parent/"PatientFilterAgent_main_experiment/results"
DEV = ROOT/"results/conflict_gate_dev"
T = ROOT/"data/p1_realistic"
ARMS = ("C+","D+","C++","D++")
SETS = {
    "dev":(ROOT.parent/"P1_TEXT_CONFLICT_DEV_20",V1.parent/"development/ground_truth.json",DEV/"conflict"),
    "dev_clean":(OLD/"p1_narrative_full_dev",T/"development_truth.json",DEV/"clean"),
    "split":(DATA/"split", V1/"ground_truth.json",STRESS/"split"),
    "heavy":(DATA/"heavy", V1/"ground_truth.json",STRESS/"heavy"),
    "light":(DATA/"light", V1/"ground_truth.json",STRESS/"light"),
    "v1":(ROOT.parent/"P1_TEXT_CONFLICT_106",V1/"ground_truth.json",PRIOR/"conflict"),
    "clean":(ROOT.parent/"P1_TEXT_MAIN_NARRATIVE_FULL_106",T/"test_truth.json",PRIOR/"clean"),
}


def init(plans, terms):
    global PLANS, TERMS
    PLANS, TERMS = plans,terms


def patient(job):
    directory,pid = job
    docs = load_patient_docs(directory,pid)
    batch = [r for proto,plan in PLANS.items()
             for r in run_event_paired(pid,proto,plan,docs,Offline(),TERMS)]
    return batch, len(docs)


def key(r):
    return r["patient_id"],r["protocol_id"]


def signature(r):
    return r["decision"],{c["criterion_id"]:c["status"] for c in r["criteria"]}


def audit(r):
    counts = Counter()
    refs = {c["criterion_id"]:{e["row_ref"] for e in c["evidence"]} for c in r["criteria"]}
    dup, links, unresolved = set(),set(),set()
    for cid, detail in r["trace"].get("event_audit",{}).items():
        for leaf in detail["leaves"].values():
            seen = set(leaf["sources"])
            assert seen <= refs[cid]
            assert seen == set(leaf["used"]) | set(leaf["excluded"]) | set(leaf["duplicate_of"])
            for child, parent in leaf["duplicate_of"].items():
                assert parent in seen and parent not in leaf["duplicate_of"] and child != parent
                dup.add(child)
            for event in leaf["events"]:
                assert set(event["members"]) <= seen
                if event["cross_file"]:
                    links.add(tuple(sorted(event["members"])))
            unresolved.update(leaf["unresolved"])
    counts.update(duplicates=len(dup), cross_file_links=len(links), unresolved=len(unresolved),
                  supplemented=int(bool(r["trace"]["supplements"])))
    return counts,refs


def assess(folder,labels,archive,stats,rows):
    summary = evaluate(labels,folder/"outputs.jsonl",folder/"paired.csv")
    truth = records(labels)
    reference = {(r["arm"],key(r)):signature(r) for r in load_outputs(archive/"outputs.jsonl")
                 if r["arm"] in ("C+","D+")}
    assert len(reference)==2*len(truth) and all(rows[a][k]==v for (a,k),v in reference.items())
    for a,s in summary.items():
        p = rows[a]
        s.update(correct=sum(p[k][0]==expected(t) for k,t in truth.items()),
                 criteria_correct=sum(p[k][1][cid]==st for k,t in truth.items() for cid,st in t["criteria"].items()),
                 criteria_total=sum(len(t["criteria"]) for t in truth.values()),
                 unnecessary_reviews=sum(t["evidence_sufficient"] and p[k][0]=="pending_review" for k,t in truth.items()),
                 unsupported=sum(not t["evidence_sufficient"] and p[k][0]!="pending_review" for k,t in truth.items()),
                 sufficient_correct=sum(t["evidence_sufficient"] and p[k][0]==expected(t) for k,t in truth.items()),
                 p1_correct=sum(p[k][0]==expected(t) for k,t in truth.items() if not k[1].startswith("PROTO-HARD-")),
                 hard_correct=sum(p[k][0]==expected(t) for k,t in truth.items() if k[1].startswith("PROTO-HARD-")),
                 trace_counts=stats[a])
    comparisons = {}
    with (folder/"changes.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w = csv.writer(f)
        w.writerow(["patient","protocol","from_arm","to_arm","expected","before","after","changed_criteria"])
        for a,b in (("C+","C++"),("D+","D++"),("C++","D++"),("C+","D+")):
            changed, fixed, lost = set(),set(),set()
            criteria_changed = 0
            for k,t in truth.items():
                x,y = rows[a][k],rows[b][k]
                if x==y:
                    continue
                diff = [cid for cid in x[1] if x[1][cid]!=y[1][cid]]
                criteria_changed += len(diff)
                w.writerow([*k,a,b,expected(t),x[0],y[0]," ".join(diff)])
                if x[0]!=y[0]:
                    changed.add(k)
                    if y[0]==expected(t):
                        fixed.add(k)
                    if x[0]==expected(t):
                        lost.add(k)
            comparisons[a+"->"+b] = dict(changed=len(changed),fixed=len(fixed),regressed=len(lost),
                patients_fixed=len({k[0] for k in fixed}),criteria_changed=criteria_changed)
    return dict(scores=summary,paired=comparisons,archived_decisions_and_statuses_match=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("levels",nargs="+",choices=list(SETS))
    parser.add_argument("--workers",type=int,default=6)
    args=parser.parse_args()
    frozen=read(PRIOR/"summary.json")
    dbpath=OLD/"text_main_ce8b789/terminology_only.sqlite"
    hashes=dict(frozen["sha256"])
    for p in (ROOT/"src/agent/event_gate.py",Path(__file__).resolve()):
        hashes[str(p.relative_to(ROOT))]=sha(p)
    def check():
        assert all(sha(ROOT/f)==h for f,h in hashes.items())
        assert sha(dbpath)==frozen["terminology_sha256"]
    check()
    db=Database(str(dbpath))
    assert db.query("SELECT name FROM sqlite_master WHERE type='table'")["rows"]==[["terminology"]]
    terms=Terminology(db,synonyms=load_synonyms(str(ROOT/"data/synonyms.json")))
    cache=ROOT/"results/optimized_ef0c9b7_qwen/plans"
    with patch("scripts.run_text_scd_dev.LLMClient",Offline):
        plans={p.stem:get_plan(p,load_protocol(ROOT/"protocols_realistic"/p.name),terms)
               for p in sorted(cache.glob("PROTO-*.json"))}
    assert len(plans)==7
    with ProcessPoolExecutor(args.workers,initializer=init,initargs=(plans,terms)) as pool:
        for level in args.levels:
            directory,labels,archive=SETS[level]
            patients=sorted(list_note_patients(directory))
            assert len(patients)==(20 if level.startswith("dev") else 106)
            folder=OUT/level
            folder.mkdir(exist_ok=True,parents=True)
            rows={a:{} for a in ARMS}
            stats={a:Counter() for a in ARMS}
            doc_count=0
            with (folder/"outputs.jsonl").open("w",encoding="utf8") as f:
                for i,(batch,count) in enumerate(pool.map(patient,[(directory,p) for p in patients]),1):
                    doc_count+=count
                    seen={}
                    for r in batch:
                        a,k=r["arm"],key(r)
                        assert k not in rows[a] and not r["trace"]["llm_extraction"]
                        totals,refs=audit(r)
                        stats[a].update(totals)
                        assert seen.setdefault((k,a[0]),refs)==refs
                        rows[a][k]=signature(r)
                        f.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")
                    if i%40==0:
                        print(level,i,flush=True)
            report=assess(folder,labels,archive,stats,rows)
            check()
            report.update(hashes=hashes,patients=len(patients),model_calls=0,documents=doc_count)
            write(folder/"summary.json",report)
            print(level,doc_count,{a:(s["correct"],s["criteria_correct"]) for a,s in report["scores"].items()},flush=True)


if __name__=="__main__":
    main()
