"""Score the frozen P1 hard S/C/D experiment and record diagnostic counts."""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.eval.harness import evaluate  # noqa: E402

NAMES=("bp","metabolic","insurance")

def load(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

def main():
    cohort=json.loads((ROOT/"data/p1_hard/cohort.json").read_text(encoding="utf-8"))
    ids=set(cohort["test"])
    alltruth=json.loads((ROOT/"data/p1_hard/ground_truth.json").read_text(encoding="utf-8"))
    truth={"version":alltruth["version"],"records":[x for x in alltruth["records"] if x["patient_id"] in ids]}
    expected={(x["patient_id"],x["protocol_id"]) for x in truth["records"]}
    oracle={(x["patient_id"],x["protocol_id"]):x for x in truth["records"]}
    results=ROOT/"results"; results.mkdir(exist_ok=True)
    gt_path=results/"p1_hard_test_truth.json"
    gt_path.write_text(json.dumps(truth,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    by_arm={}
    for arm in "SCD":
        rows=load(results/"p1_hard_S_test.jsonl") if arm=="S" else [x for n in NAMES for x in load(results/f"p1_hard_{n}_{arm}_test.jsonl")]
        keys=[(x["patient_id"],x["protocol_id"]) for x in rows]
        if len(keys)!=len(set(keys)) or set(keys)!=expected or any(x["arm"]!=arm for x in rows):
            raise ValueError(f"Incomplete or duplicated {arm} results")
        rows.sort(key=lambda x:(x["patient_id"],x["protocol_id"]))
        by_arm[arm]=rows
        if arm!="S":
            (results/f"p1_hard_{arm}_test.jsonl").write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows),encoding="utf-8")
    combined=[x for arm in "SCD" for x in by_arm[arm]]
    combined_path=results/"p1_hard_SCD_test.jsonl"
    combined_path.write_text("".join(json.dumps(x,ensure_ascii=False)+"\n" for x in combined),encoding="utf-8")
    metrics=evaluate(gt_path,combined_path,results/"results_p1_hard_SCD_test.csv")
    detail={}; errors=[]
    for arm,rows in by_arm.items():
        status_err=Counter();decision_err=Counter();extra_pending=Counter();usage=Counter();backtracks=Counter()
        for r in rows:
            key=(r["patient_id"],r["protocol_id"]);o=oracle[key]
            expected_dec=o["true_decision"] if o["evidence_sufficient"] else "pending_review"
            if r["decision"]!=expected_dec:
                decision_err[r["protocol_id"]]+=1
                if r["decision"]=="pending_review" and o["evidence_sufficient"]:extra_pending[r["protocol_id"]]+=1
            for c in r["criteria"]:
                want=o["criteria"][c["criterion_id"]]
                if c["status"]!=want:
                    status_err[(r["protocol_id"],c["criterion_id"],want,c["status"])]+=1
                    errors.append({"arm":arm,"patient_id":r["patient_id"],"protocol_id":r["protocol_id"],"criterion_id":c["criterion_id"],
                                   "expected_status":want,"observed_status":c["status"],"evidence_rows":len(c["evidence"]),"reason":c["reason"]})
            tr=r.get("trace",{});usage["calls"]+=tr.get("model_calls",0)
            usage["prompt_tokens"]+=tr.get("token_usage",{}).get("prompt",0)
            usage["completion_tokens"]+=tr.get("token_usage",{}).get("completion",0)
            usage["case_seconds"]+=tr.get("seconds",0)
            for step in tr.get("steps",[]):
                if step.get("name")=="coverage":
                    m=re.search(r"回退\s*(\d+)\s*轮",step.get("summary",""))
                    if m:backtracks[int(m.group(1))]+=1
        detail[arm]={"decisions":dict(Counter(r["decision"] for r in rows)),
                     "decision_errors_by_protocol":dict(decision_err),"extra_pending_by_protocol":dict(extra_pending),
                     "criterion_status_errors":sum(status_err.values()),
                     "criterion_error_types":[{"protocol_id":k[0],"criterion_id":k[1],"expected":k[2],"observed":k[3],"n":v} for k,v in sorted(status_err.items())],
                     "nonexhaustive_criteria":sum(not c["coverage"]["exhaustive"] for r in rows for c in r["criteria"]),
                     "coverage_backtrack_distribution":dict(backtracks),"usage":dict(usage)}
    paired=[]
    c={(x["patient_id"],x["protocol_id"]):x for x in by_arm["C"]}
    d={(x["patient_id"],x["protocol_id"]):x for x in by_arm["D"]}
    for key in sorted(expected):
        if c[key]["decision"]!=d[key]["decision"]:
            paired.append({"patient_id":key[0],"protocol_id":key[1],"C":c[key]["decision"],"D":d[key]["decision"]})
    report={"split":"test","n_cases_per_arm":len(expected),"n_missing":sum(not x["evidence_sufficient"] for x in truth["records"]),
            "n_eligible":sum(x["true_decision"]=="eligible" for x in truth["records"]),
            "metrics":metrics,"detail":detail,"C_D_decision_disagreements":len(paired),"C_D_disagreement_cases":paired}
    (results/"summary_p1_hard_SCD_test.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (results/"p1_hard_criterion_errors.json").write_text(json.dumps(errors,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=="__main__":main()
