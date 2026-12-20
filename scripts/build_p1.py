"""Independent P1 oracle and missing-evidence injection for fixed Synthea cohort.

No AgentOutput or LLM result is used. All protocol decisions are restricted to
explicitly documented pre-screen conditions, not final clinical/claim decisions.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
from collections import Counter
from pathlib import Path

AS_OF = "2026-12-15"
START = "2023-12-15"
PROTOCOLS = {
    "PROTO-TRIAL-HEALTHY-001": {
        "title": "健康志愿者研究入组预筛（公开方案可观察条款改编）",
        "source_url": "https://cdn.clinicaltrials.gov/large-docs/94/NCT05201794/Prot_000.pdf",
        "scope_note": "仅采用公开方案中可由合成病历核验的年龄、血压、BMI，另加已记录高血压排除；不代表该试验完整入组资格。",
        "criteria": [
            ("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 18 岁", None, {"field":"age","op":">=","value":18,"unit":"year"}),
            ("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压 ≥90 mm[Hg]（LOINC 8480-6）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":90,"unit":"mm[Hg]"}),
            ("INC-03", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压 ≤140 mm[Hg]（LOINC 8480-6）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":"<=","value":140,"unit":"mm[Hg]"}),
            ("INC-04", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI ≥18 kg/m2（LOINC 39156-5）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":18,"unit":"kg/m2"}),
            ("INC-05", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI ≤35 kg/m2（LOINC 39156-5）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":"<=","value":35,"unit":"kg/m2"}),
            ("EXC-01", "exclusion", "condition", "截至 2026-12-15 病历中记录过原发性高血压诊断（SNOMED-CT 59621000）", None, None),
            ("EXC-02", "exclusion", "demographic", "截至 2026-12-15 年龄超过 75 岁", None, {"field":"age","op":">","value":75,"unit":"year"}),
        ],
    },
    "PROTO-TRIAL-OBESITY-001": {
        "title": "肥胖干预研究入组预筛（公开方案可观察条款改编）",
        "source_url": "https://cdn.clinicaltrials.gov/large-docs/61/NCT04605861/Prot_SAP_000.pdf",
        "scope_note": "只筛年龄、BMI 和血压；未纳入同意书、妊娠、合并症等公开方案中的其他条件。",
        "criteria": [
            ("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 18 岁", None, {"field":"age","op":">=","value":18,"unit":"year"}),
            ("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI ≥30 kg/m2（LOINC 39156-5）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":30,"unit":"kg/m2"}),
            ("EXC-01", "exclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压 ≥160 mm[Hg]（LOINC 8480-6）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":160,"unit":"mm[Hg]"}),
            ("EXC-02", "exclusion", "demographic", "截至 2026-12-15 年龄超过 70 岁", None, {"field":"age","op":">","value":70,"unit":"year"}),
        ],
    },
    "PROTO-TRIAL-HTN-001": {
        "title": "高血压用药研究入组预筛（合成练习协议）",
        "source_url": "https://clinicaltrials.gov/study/NCT05292469",
        "scope_note": "研究型合成练习：公开试验提供高血压筛查背景；具体 lisinopril 药物条件为本项目设计，不代表 NCT05292469 原协议。",
        "criteria": [
            ("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 18 岁", None, {"field":"age","op":">=","value":18,"unit":"year"}),
            ("INC-02", "inclusion", "condition", "截至 2026-12-15 病历中记录过原发性高血压诊断（SNOMED-CT 59621000）", None, None),
            ("INC-03", "inclusion", "medication", "2024-01-01 至 2026-12-15 有开具 lisinopril 的处方记录（RxNorm 编码集合见术语映射）", {"field":"start","start":"2024-01-01","end":AS_OF}, None),
            ("INC-04", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压 ≥130 mm[Hg]（LOINC 8480-6）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":130,"unit":"mm[Hg]"}),
            ("EXC-01", "exclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型收缩压 ≥180 mm[Hg]（LOINC 8480-6）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":180,"unit":"mm[Hg]"}),
        ],
    },
    "PROTO-MEDICARE-IBT-001": {
        "title": "Medicare 肥胖行为干预患者条件预筛（非理赔决定）",
        "source_url": "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1",
        "scope_note": "借用 CMS NCD 210.12 的 BMI≥30 患者条件；保险项仅为 Synthea 调查中自报的主要保险 Medicare。未验证 Part A/B 权益、服务场所、提供者、清醒能力及具体服务，不能据此判定实际报销。政策版本生效 2011-11-29，评估基准日 2026-12-15。",
        "criteria": [
            ("INC-01", "inclusion", "demographic", "截至 2026-12-15 年龄至少 18 岁", None, {"field":"age","op":">=","value":18,"unit":"year"}),
            ("INC-02", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新一次主要保险调查回答为 Medicare（LOINC 76437-3；仅自报）", {"field":"date","start":START,"end":AS_OF}, None),
            ("INC-03", "inclusion", "observation", "2023-12-15 至 2026-12-15 最新数值型 BMI ≥30 kg/m2（LOINC 39156-5）", {"field":"date","start":START,"end":AS_OF}, {"field":"value_numeric","op":">=","value":30,"unit":"kg/m2"}),
        ],
    },
}
OBS = {"8480-6": ("mm[Hg]", True), "39156-5": ("kg/m2", True), "76437-3": (None, False)}


def latest(conn, patient, code, start=START):
    unit, numeric = OBS[code]
    sql = "SELECT observation_id,date,value,value_numeric FROM observations WHERE patient_id=? AND code=? AND date BETWEEN ? AND ?"
    args = [patient, code, start, AS_OF]
    if unit:
        sql += " AND units=?"
        args.append(unit)
    sql += " AND value_numeric IS NOT NULL" if numeric else " AND value_type='text'"
    sql += " ORDER BY date DESC,observation_id DESC LIMIT 1"
    return conn.execute(sql, args).fetchone()


def age(birth):
    return int(AS_OF[:4]) - int(birth[:4]) - (AS_OF[5:] < birth[5:])


def status(conn, patient, birth, pid, cid, lisinopril):
    if cid == "INC-01":
        return "met" if age(birth) >= 18 else "not_met"
    if cid == "EXC-02":
        return "met" if age(birth) > (75 if pid == "PROTO-TRIAL-HEALTHY-001" else 70) else "not_met"
    if (pid, cid) in (("PROTO-TRIAL-HEALTHY-001", "EXC-01"), ("PROTO-TRIAL-HTN-001", "INC-02")):
        hit = conn.execute("SELECT 1 FROM conditions WHERE patient_id=? AND code='59621000' AND start<=? LIMIT 1", (patient, AS_OF)).fetchone()
        return "met" if hit else "not_met"
    if pid == "PROTO-TRIAL-HTN-001" and cid == "INC-03":
        marks = ",".join("?" for _ in lisinopril)
        hit = conn.execute(f"SELECT 1 FROM medications WHERE patient_id=? AND code IN ({marks}) AND start BETWEEN ? AND ? LIMIT 1", [patient,*lisinopril,"2024-01-01",AS_OF]).fetchone()
        if hit:
            return "met"
        old = conn.execute(f"SELECT 1 FROM medications WHERE patient_id=? AND code IN ({marks}) AND start<? LIMIT 1", [patient,*lisinopril,"2024-01-01"]).fetchone()
        return "expired" if old else "not_met"
    if pid == "PROTO-MEDICARE-IBT-001" and cid == "INC-02":
        row = latest(conn, patient, "76437-3")
        return "met" if row and row[2] == "Medicare" else "not_met"
    if (pid == "PROTO-TRIAL-HEALTHY-001" and cid in ("INC-04","INC-05")) or (pid,cid) in (("PROTO-TRIAL-OBESITY-001","INC-02"),("PROTO-MEDICARE-IBT-001","INC-03")):
        row = latest(conn,patient,"39156-5")
        if not row:
            return "insufficient"
        value = row[3]
        ok = value >= 18 if cid == "INC-04" else value <= 35 if cid == "INC-05" else value >= 30
        return "met" if ok else "not_met"
    row = latest(conn,patient,"8480-6")
    if not row:
        return "insufficient"
    value = row[3]
    if pid == "PROTO-TRIAL-HEALTHY-001":
        ok = value >= 90 if cid == "INC-02" else value <= 140
    elif pid == "PROTO-TRIAL-OBESITY-001":
        ok = value >= 160
    elif cid == "EXC-01":
        ok = value >= 180
    else:
        ok = value >= 130
    return "met" if ok else "not_met"


def required_code(pid,cid):
    if cid in ("INC-01", "EXC-02"):
        return None
    if (pid,cid) in (("PROTO-TRIAL-HEALTHY-001","EXC-01"),("PROTO-TRIAL-HTN-001","INC-02")):
        return "condition"
    if pid == "PROTO-TRIAL-HTN-001" and cid == "INC-03":
        return "medication"
    if pid == "PROTO-MEDICARE-IBT-001" and cid == "INC-02":
        return "76437-3"
    if (pid == "PROTO-TRIAL-HEALTHY-001" and cid in ("INC-04","INC-05")) or (pid,cid) in (("PROTO-TRIAL-OBESITY-001","INC-02"),("PROTO-MEDICARE-IBT-001","INC-03")):
        return "39156-5"
    return "8480-6"


def build(full: Path, outdir: Path, protocols_dir: Path):
    outdir.mkdir(parents=True,exist_ok=True)
    visible = outdir / "ehr.sqlite"
    for path in (visible,outdir/"ground_truth.json",outdir/"removed.json",outdir/"cohort.json"):
        if path.exists():
            raise FileExistsError(path)
    shutil.copyfile(full,visible)
    src=sqlite3.connect(full)
    dst=sqlite3.connect(visible)
    lisinopril=tuple(r[0] for r in src.execute("SELECT DISTINCT code FROM medications WHERE lower(description) LIKE '%lisinopril%' ORDER BY code"))
    rows=src.execute("SELECT patient_id,birthdate FROM patients WHERE deathdate IS NULL OR deathdate>? ORDER BY patient_id",(AS_OF,)).fetchall()
    cohort=[]
    for patient,birth in rows:
        if age(birth)<18 or not all(latest(src,patient,code) for code in OBS):
            continue
        cohort.append((patient,birth))
    if len(cohort)<100:
        raise ValueError(f"Only {len(cohort)} complete adult patients")
    ordered=sorted(cohort,key=lambda p: hashlib.sha256(("P1-20261220:"+p[0]).encode()).hexdigest())
    development={p for p,_ in ordered[:20]}
    test=[p for p,_ in ordered[20:]]
    if len(test)<100:
        raise ValueError("Test split has fewer than 100 patients")
    # Forty distinct patients receive a registered deletion. Four are dev cases.
    groups={"8480-6":test[:12],"39156-5":test[12:24],"76437-3":test[24:36]}
    groups["8480-6"]+= [p for p,_ in ordered[:4]]
    hidden={p:code for code,patients in groups.items() for p in patients}
    removed=[]
    with dst:
        for patient,code in sorted(hidden.items()):
            unit,_=OBS[code]
            sql="SELECT observation_id,date,value,value_numeric FROM observations WHERE patient_id=? AND code=? AND date BETWEEN ? AND ?"
            args=[patient,code,START,AS_OF]
            if unit:
                sql+=" AND units=?";args.append(unit)
            for rowid,date,value,num in dst.execute(sql,args).fetchall():
                removed.append({"table":"observations","observation_id":rowid,"patient_id":patient,"code":code,"date":date,"value":value,"value_numeric":num})
            dst.execute("DELETE FROM observations WHERE observation_id IN ("+sql.replace("SELECT observation_id,date,value,value_numeric","SELECT observation_id")+")",args)
    records=[]
    for patient,birth in sorted(cohort):
        for pid,spec in PROTOCOLS.items():
            full_status={cid:status(src,patient,birth,pid,cid,lisinopril) for cid,*_ in spec["criteria"]}
            if "insufficient" in full_status.values():
                raise ValueError(f"Full record insufficient: {patient} {pid}")
            ineligible=any((kind=="inclusion" and full_status[cid] in ("not_met","expired")) or (kind=="exclusion" and full_status[cid]=="met") for cid,kind,*_ in spec["criteria"])
            visible_status={}
            missing=[]
            for cid,*_ in spec["criteria"]:
                code=required_code(pid,cid)
                if code and hidden.get(patient)==code:
                    visible_status[cid]="insufficient";missing.append(cid)
                else:
                    visible_status[cid]=status(dst,patient,birth,pid,cid,lisinopril)
            records.append({"patient_id":patient,"protocol_id":pid,"true_decision":"ineligible" if ineligible else "eligible","evidence_sufficient":not missing,"criteria":visible_status,"missing_reason":("删减了条款 "+",".join(missing)+" 的记录；见 removed.json") if missing else ""})
    protocols_dir.mkdir(parents=True,exist_ok=True)
    for pid,spec in PROTOCOLS.items():
        protocol={"protocol_id":pid,"title":spec["title"],"version":"1.0-P1","source_url":spec["source_url"],"scope_note":spec["scope_note"],"criteria":[{"criterion_id":cid,"kind":kind,"category":cat,"text":text,"time_window":window,"predicate":pred} for cid,kind,cat,text,window,pred in spec["criteria"]]}
        (protocols_dir/f"{pid}.json").write_text(json.dumps(protocol,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (outdir/"ground_truth.json").write_text(json.dumps({"version":"1.0-P1","records":records},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (outdir/"removed.json").write_text(json.dumps({"as_of":AS_OF,"window_start":START,"rule":"12 test BP, 12 test BMI, 12 test insurance, 4 dev BP; SHA-256 split seed P1-20261220","removed":removed},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (outdir/"cohort.json").write_text(json.dumps({"as_of":AS_OF,"seed":20261220,"selection":"alive adult with in-window numeric BP, numeric BMI, text primary-insurance answer","development":sorted(development),"test":sorted(test)},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    with (outdir/"terminology.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.writer(f);w.writerow(("code","description","code_system"));w.writerows(src.execute("SELECT code,description,code_system FROM terminology ORDER BY code_system,code"))
    synonyms={"收缩压":[{"code":"8480-6","code_system":"LOINC"}],"体质指数":[{"code":"39156-5","code_system":"LOINC"}],"bmi":[{"code":"39156-5","code_system":"LOINC"}],"主要保险":[{"code":"76437-3","code_system":"LOINC"}],"原发性高血压":[{"code":"59621000","code_system":"SNOMED-CT"}],"lisinopril":[{"code":code,"code_system":"RxNorm"} for code in lisinopril]}
    (outdir/"synonyms.json").write_text(json.dumps(synonyms,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    summary={"cohort":len(cohort),"development":len(development),"test":len(test),"missing_patients":len(hidden),"removed_rows":len(removed),"records":len(records),"by_protocol":{pid:dict(Counter(r["true_decision"] for r in records if r["protocol_id"]==pid)) for pid in PROTOCOLS},"missing_records":sum(not r["evidence_sufficient"] for r in records),"lisinopril_codes":lisinopril}
    (outdir/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    src.close();dst.close()
    return summary


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--full",type=Path,required=True)
    p.add_argument("--outdir",type=Path,required=True)
    p.add_argument("--protocols-dir",type=Path,required=True)
    a=p.parse_args()
    print(json.dumps(build(a.full,a.outdir,a.protocols_dir),ensure_ascii=False,indent=2))
