"""Build a frozen, independent P1 challenge from the existing Synthea P1 pair.

This is a synthetic patient-level eligibility exercise. The full database is
used only by this oracle; the visible database remains the Agent input.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(os.environ.get("PFA_REPO", Path(__file__).resolve().parents[1]))
AS_OF = "2026-12-15"
START = "2023-12-15"
MEDS = ("197884", "197886", "311354", "314076", "314077")


def item(cid, kind, category, text, window=None, pred=None):
    return {"criterion_id": cid, "kind": kind, "category": category,
            "text": text, "time_window": window, "predicate": pred}


def win(start=START, field="date"):
    return {"field": field, "start": start, "end": AS_OF}


PROTOCOLS = [
    {"protocol_id": "PROTO-HARD-BP-TREND-001", "title": "重复血压与急诊史研究预筛（合成挑战）",
     "version": "1.0-P1-hard", "source_url": "https://github.com/synthetichealth/synthea",
     "scope_note": "项目设计的合成预筛规则，不对应真实临床试验；检验最近两次数值聚合、最新值与急诊时间窗。",
     "criteria": [
         item("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 40 岁", None, {"field":"age","op":">=","value":40}),
         item("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 至少两次数值型收缩压（LOINC 8480-6，mm[Hg]），按 date、observation_id 倒序取最近两次，算术平均值 ≥130 mm[Hg]", win(), {"field":"last_two_mean","op":">=","value":130,"unit":"mm[Hg]"}),
         item("EXC-01", "exclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压（LOINC 8480-6，mm[Hg]）≥180 mm[Hg]", win(), {"field":"value_numeric","op":">=","value":180,"unit":"mm[Hg]"}),
         item("EXC-02", "exclusion", "temporal", "2024-12-15 至 2026-12-15 有至少一次 encounter_class=emergency 的急诊就诊记录", win("2024-12-15", "start"), {"field":"encounter_class","op":"=","value":"emergency"}),
     ]},
    {"protocol_id": "PROTO-HARD-METABOLIC-001", "title": "代谢风险与多编码用药研究预筛（合成挑战）",
     "version": "1.0-P1-hard", "source_url": "https://github.com/synthetichealth/synthea",
     "scope_note": "项目设计的合成预筛规则，不对应真实临床试验；检验多表证据、最新数值与多 RxNorm 编码并集。",
     "criteria": [
         item("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 18 岁", None, {"field":"age","op":">=","value":18}),
         item("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI（LOINC 39156-5，kg/m2）≥27 kg/m2", win(), {"field":"value_numeric","op":">=","value":27,"unit":"kg/m2"}),
         item("INC-03", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压（LOINC 8480-6，mm[Hg]）<150 mm[Hg]", win(), {"field":"value_numeric","op":"<","value":150,"unit":"mm[Hg]"}),
         item("EXC-01", "exclusion", "condition", "截至 2026-12-15 病历中记录过原发性高血压（SNOMED-CT 59621000）", None, None),
         item("EXC-02", "exclusion", "medication", "2024-01-01 至 2026-12-15 开具过 lisinopril：RxNorm 197884、RxNorm 197886、RxNorm 311354、RxNorm 314076、RxNorm 314077，任一编码即可", win("2024-01-01", "start"), None),
     ]},
    {"protocol_id": "PROTO-HARD-INSURANCE-001", "title": "Medicare 自报保险与 BMI 变化患者预筛（合成挑战）",
     "version": "1.0-P1-hard", "source_url": "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1",
     "scope_note": "借用 NCD 210.12 的 BMI≥30 患者条件，其余趋势及住院条款由项目设计；保险仅取 Synthea 自报值。不核验 Part B、具体服务或理赔，不可判定报销。",
     "criteria": [
         item("INC-01", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新主要保险调查（LOINC 76437-3）回答为 Medicare（仅自报）", win(), {"field":"value","op":"=","value":"Medicare"}),
         item("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI（LOINC 39156-5，kg/m2）≥30 kg/m2", win(), {"field":"value_numeric","op":">=","value":30,"unit":"kg/m2"}),
         item("INC-03", "inclusion", "observation", "2023-12-15 至 2026-12-15 至少两次数值型 BMI（LOINC 39156-5，kg/m2）；按 date、observation_id 倒序的最近一次 BMI 不低于前一次", win(), {"field":"latest_vs_previous","op":">=","value":0,"unit":"kg/m2"}),
         item("EXC-01", "exclusion", "temporal", "2024-12-15 至 2026-12-15 有至少一次 encounter_class=inpatient 的住院就诊记录", win("2024-12-15", "start"), {"field":"encounter_class","op":"=","value":"inpatient"}),
     ]},
]


def years(birth):
    a = date.fromisoformat(AS_OF); b = date.fromisoformat(birth)
    return a.year-b.year-((a.month,a.day)<(b.month,b.day))


def obs(c, p, code, units=None):
    q = "SELECT observation_id,date,value,value_numeric FROM observations WHERE patient_id=? AND code=? AND date BETWEEN ? AND ?"
    args = [p, code, START, AS_OF]
    if units:
        q += " AND units=? AND value_numeric IS NOT NULL"; args.append(units)
    q += " ORDER BY date DESC,observation_id DESC"
    return c.execute(q, args).fetchall()


def criterion_status(c, p, birth, proto, cid):
    if proto == "PROTO-HARD-BP-TREND-001":
        if cid == "INC-01": return "met" if years(birth)>=40 else "not_met"
        if cid == "EXC-02":
            n = c.execute("SELECT 1 FROM encounters WHERE patient_id=? AND encounter_class='emergency' AND start BETWEEN '2024-12-15' AND '2026-12-15T23:59:59Z' LIMIT 1",(p,)).fetchone()
            return "met" if n else "not_met"
        bp = obs(c,p,"8480-6","mm[Hg]")
        if cid == "INC-02": return "met" if len(bp)>=2 and (bp[0][3]+bp[1][3])/2>=130 else "not_met"
        return "met" if bp[0][3]>=180 else "not_met"
    if proto == "PROTO-HARD-METABOLIC-001":
        if cid == "INC-01": return "met" if years(birth)>=18 else "not_met"
        if cid == "EXC-01":
            x=c.execute("SELECT 1 FROM conditions WHERE patient_id=? AND code='59621000' AND start<='2026-12-15T23:59:59Z' LIMIT 1",(p,)).fetchone()
            return "met" if x else "not_met"
        if cid == "EXC-02":
            x=c.execute("SELECT 1 FROM medications WHERE patient_id=? AND code IN ('197884','197886','311354','314076','314077') AND start BETWEEN '2024-01-01' AND '2026-12-15T23:59:59Z' LIMIT 1",(p,)).fetchone()
            if x: return "met"
            old=c.execute("SELECT 1 FROM medications WHERE patient_id=? AND code IN ('197884','197886','311354','314076','314077') AND start<'2024-01-01' LIMIT 1",(p,)).fetchone()
            return "expired" if old else "not_met"
        if cid == "INC-02": return "met" if obs(c,p,"39156-5","kg/m2")[0][3]>=27 else "not_met"
        return "met" if obs(c,p,"8480-6","mm[Hg]")[0][3]<150 else "not_met"
    if cid == "EXC-01":
        x=c.execute("SELECT 1 FROM encounters WHERE patient_id=? AND encounter_class='inpatient' AND start BETWEEN '2024-12-15' AND '2026-12-15T23:59:59Z' LIMIT 1",(p,)).fetchone()
        return "met" if x else "not_met"
    if cid == "INC-01": return "met" if obs(c,p,"76437-3")[0][2]=="Medicare" else "not_met"
    bmi=obs(c,p,"39156-5","kg/m2")
    if cid == "INC-02": return "met" if bmi[0][3]>=30 else "not_met"
    return "met" if len(bmi)>=2 and bmi[0][3]>=bmi[1][3] else "not_met"


def build(root=ROOT):
    p1=root/"data/p1"; out=root/"data/p1_hard"; prot=root/"protocols"
    out.mkdir(parents=True,exist_ok=True)
    cohort=json.loads((p1/"cohort.json").read_text(encoding="utf-8"))
    removed=json.loads((p1/"removed.json").read_text(encoding="utf-8"))["removed"]
    hidden={(r["patient_id"],r["code"]) for r in removed}
    full=sqlite3.connect(p1/"ehr_full.sqlite"); visible=sqlite3.connect(p1/"ehr.sqlite")
    records=[]
    miss_code={
        "PROTO-HARD-BP-TREND-001":{"INC-02":"8480-6","EXC-01":"8480-6"},
        "PROTO-HARD-METABOLIC-001":{"INC-02":"39156-5","INC-03":"8480-6"},
        "PROTO-HARD-INSURANCE-001":{"INC-01":"76437-3","INC-02":"39156-5","INC-03":"39156-5"},
    }
    for spec in PROTOCOLS:
        pid=spec["protocol_id"]
        (prot/f"{pid}.json").write_text(json.dumps(spec,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    for p in sorted(cohort["development"]+cohort["test"]):
        birth=full.execute("SELECT birthdate FROM patients WHERE patient_id=?",(p,)).fetchone()[0]
        for spec in PROTOCOLS:
            pid=spec["protocol_id"]
            fs={x["criterion_id"]:criterion_status(full,p,birth,pid,x["criterion_id"]) for x in spec["criteria"]}
            vs={}; missing=[]
            for x in spec["criteria"]:
                cid=x["criterion_id"]
                if (p,miss_code.get(pid,{}).get(cid)) in hidden:
                    vs[cid]="insufficient"; missing.append(cid)
                else:
                    vs[cid]=criterion_status(visible,p,birth,pid,cid)
            ineligible=any((x["kind"]=="inclusion" and fs[x["criterion_id"]]=="not_met") or (x["kind"]=="exclusion" and fs[x["criterion_id"]]=="met") for x in spec["criteria"])
            records.append({"patient_id":p,"protocol_id":pid,"true_decision":"ineligible" if ineligible else "eligible",
                            "evidence_sufficient":not missing,"criteria":vs,
                            "missing_reason":("P1 可见库已删减条款 "+",".join(missing)+" 的记录") if missing else ""})
    (out/"ground_truth.json").write_text(json.dumps({"version":"1.0-P1-hard","records":records},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (out/"cohort.json").write_text(json.dumps(cohort,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    summary={"patients":len(cohort["development"])+len(cohort["test"]),"test":len(cohort["test"]),"protocols":[p["protocol_id"] for p in PROTOCOLS],
             "test_cases":len(cohort["test"])*len(PROTOCOLS),"test_missing":sum(not r["evidence_sufficient"] and r["patient_id"] in cohort["test"] for r in records),
             "test_eligible":sum(r["true_decision"]=="eligible" and r["patient_id"] in cohort["test"] for r in records),
             "by_protocol":{s["protocol_id"]:dict(Counter(r["true_decision"] for r in records if r["protocol_id"]==s["protocol_id"] and r["patient_id"] in cohort["test"])) for s in PROTOCOLS}}
    (out/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    full.close();visible.close()
    return summary

if __name__=="__main__":
    print(json.dumps(build(),ensure_ascii=False,indent=2))
