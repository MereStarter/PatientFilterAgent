"""Independent fixed SQL baseline for the frozen P1 hard challenge.

Reads only visible EHR, cohort and protocols. Does not read the full EHR or GT.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date
from pathlib import Path

IDS=("PROTO-HARD-BP-TREND-001","PROTO-HARD-METABOLIC-001","PROTO-HARD-INSURANCE-001")
MEDS=("197884","197886","311354","314076","314077")
AS_OF="2026-12-15"

def years(b):
    a=date.fromisoformat(AS_OF); b=date.fromisoformat(b)
    return a.year-b.year-((a.month,a.day)<(b.month,b.day))

def fetch(c,table,patient,code=None,start=None,units=None,klass=None):
    col="date" if table=="observations" else "start"
    key={"observations":"observation_id","conditions":"condition_id","medications":"medication_id","encounters":"encounter_id"}[table]
    q=f"SELECT * FROM {table} WHERE patient_id=?"; args=[patient]
    if code:
        marks=",".join("?" for _ in code)
        q+=f" AND code IN ({marks})"; args.extend(code)
    if start: q+=f" AND {col} BETWEEN ? AND ?"; args.extend((start,"2026-12-15T23:59:59Z"))
    if units: q+=" AND units=? AND value_numeric IS NOT NULL"; args.append(units)
    if klass: q+=" AND encounter_class=?"; args.append(klass)
    q+=f" ORDER BY {col} DESC,{key} DESC"
    rows=[dict(r) for r in c.execute(q,args)]
    ev=[{"table":table,"row_ref":f"{table}.{key}={r[key]}","query":q,
         "code":r.get("code"),"code_system":{"observations":"LOINC","conditions":"SNOMED-CT","medications":"RxNorm","encounters":"SNOMED-CT"}[table],
         "description":r.get("description") or "","value":r.get("value"),"value_numeric":r.get("value_numeric"),"units":r.get("units"),
         "date":r.get(col),"extra":r} for r in rows]
    return rows,ev

def one(c,p,birth,pid,cid):
    if (pid,cid) in ((IDS[0],"INC-01"),(IDS[1],"INC-01")):
        need=40 if pid==IDS[0] else 18
        row=dict(c.execute("SELECT * FROM patients WHERE patient_id=?",(p,)).fetchone())
        ev={"table":"patients","row_ref":f"patients.patient_id={p}","query":"SELECT * FROM patients WHERE patient_id=:patient_id","code":None,
            "code_system":None,"description":"","value":None,"value_numeric":None,"units":None,"date":None,"extra":row}
        return ("met" if years(birth)>=need else "not_met"),[ev],["patients"],[]
    if (pid,cid)==(IDS[0],"EXC-02") or (pid,cid)==(IDS[2],"EXC-01"):
        klass="emergency" if pid==IDS[0] else "inpatient"
        rows,ev=fetch(c,"encounters",p,start="2024-12-15",klass=klass)
        return ("met" if rows else "not_met"),ev,["encounters"],[]
    if (pid,cid)==(IDS[1],"EXC-01"):
        rows,ev=fetch(c,"conditions",p,code=("59621000",))
        rows=[r for r in rows if r["start"]<="2026-12-15T23:59:59Z"]
        return ("met" if rows else "not_met"),ev,["conditions"],["59621000"]
    if (pid,cid)==(IDS[1],"EXC-02"):
        rows,ev=fetch(c,"medications",p,code=MEDS,start="2024-01-01")
        if rows:return "met",ev,["medications"],list(MEDS)
        old,old_ev=fetch(c,"medications",p,code=MEDS)
        old_ev=[v for r,v in zip(old,old_ev) if r["start"]<"2024-01-01"]
        return ("expired" if old_ev else "not_met"),old_ev[:1],["medications"],list(MEDS)
    if (pid,cid)==(IDS[2],"INC-01"):
        rows,ev=fetch(c,"observations",p,code=("76437-3",),start="2023-12-15")
        return ("met" if rows and rows[0]["value"]=="Medicare" else "insufficient" if not rows else "not_met"),ev[:1],["observations"],["76437-3"]
    bmi=(pid==IDS[1] and cid=="INC-02") or pid==IDS[2]
    code="39156-5" if bmi else "8480-6"
    rows,ev=fetch(c,"observations",p,code=(code,),start="2023-12-15",units="kg/m2" if bmi else "mm[Hg]")
    if not rows: return "insufficient",[],["observations"],[code]
    if (pid,cid)==(IDS[0],"INC-02"):
        state="met" if len(rows)>=2 and (rows[0]["value_numeric"]+rows[1]["value_numeric"])/2>=130 else "not_met"
        return state,ev[:2],["observations"],[code]
    if (pid,cid)==(IDS[2],"INC-03"):
        state="met" if len(rows)>=2 and rows[0]["value_numeric"]>=rows[1]["value_numeric"] else "not_met"
        return state,ev[:2],["observations"],[code]
    value=rows[0]["value_numeric"]
    good={
        (IDS[0],"EXC-01"):value>=180,
        (IDS[1],"INC-02"):value>=27,
        (IDS[1],"INC-03"):value<150,
        (IDS[2],"INC-02"):value>=30,
    }[(pid,cid)]
    return ("met" if good else "not_met"),ev[:1],["observations"],[code]

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db",type=Path,required=True);ap.add_argument("--cohort",type=Path,required=True)
    ap.add_argument("--protocols-dir",type=Path,required=True);ap.add_argument("--split",choices=("development","test"),required=True)
    ap.add_argument("--out",type=Path,required=True);a=ap.parse_args()
    ids=json.loads(a.cohort.read_text(encoding="utf-8"))[a.split]
    protos={pid:json.loads((a.protocols_dir/f"{pid}.json").read_text(encoding="utf-8")) for pid in IDS}
    c=sqlite3.connect(a.db);c.row_factory=sqlite3.Row
    a.out.parent.mkdir(parents=True,exist_ok=True)
    with a.out.open("w",encoding="utf-8") as out:
        for p in ids:
            birth=c.execute("SELECT birthdate FROM patients WHERE patient_id=?",(p,)).fetchone()[0]
            for pid,proto in protos.items():
                crit=[]
                for clause in proto["criteria"]:
                    cid=clause["criterion_id"]
                    st,ev,tables,codes=one(c,p,birth,pid,cid)
                    crit.append({"criterion_id":cid,"status":st,"reason":"固定 SQL 基线按可见证据和预注册规则计算",
                                 "evidence":ev,"coverage":{"codes_searched":codes,"tables_queried":tables,"exhaustive":True,"gap_note":""}})
                statuses={x["criterion_id"]:x["status"] for x in crit}
                if "insufficient" in statuses.values(): decision="pending_review"
                elif any((x["kind"]=="inclusion" and statuses[x["criterion_id"]] in ("not_met","expired")) or (x["kind"]=="exclusion" and statuses[x["criterion_id"]]=="met") for x in proto["criteria"]): decision="ineligible"
                else: decision="eligible"
                out.write(json.dumps({"patient_id":p,"protocol_id":pid,"arm":"S","model":"fixed-sql","decision":decision,"criteria":crit,
                                      "missing_docs":[f"需补证据以判定 {x['criterion_id']}" for x in crit if x["status"]=="insufficient"],
                                      "trace":{"steps":[{"step":0,"name":"fixed_sql_p1_hard","summary":"独立固定 SQL 基线"}],"token_usage":{"prompt":0,"completion":0}}},ensure_ascii=False)+"\n")
    c.close()
    print(f"wrote {len(ids)*len(IDS)} cases to {a.out}")

if __name__=="__main__":main()
