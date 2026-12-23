"""Read-only R1 inputs and aggregation for the five published test conditions."""
import hashlib, json, statistics, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
BASE="245be1037559eaac83386dbb114b3389d69d9c70"
OUT=ROOT/"results/five_arm_holdout"
TMP=ROOT/"results/tmp/five_arm"
NEW=ROOT/"data/five_arm_holdout"
OLD=("clean","v1","light","heavy","split")
FRESH=("new_base","new_style","new_stress")
ARMS=("S","C","D","C++","D++")
def write(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def read(path):
    return json.loads(path.read_text(encoding="utf-8"))
def sha(path):
    # Normalize checkout line endings only for pre-existing text inputs.
    if path.suffix in (".json",".py",".sql") and not path.is_relative_to(ROOT/"results/one_shot_r1"):
        data=path.read_bytes().replace(b"\r\n",b"\n")
        lf_files={"src/agent/conflict_gate.py","src/agent/event_gate.py","src/agent/note_cache.py"}
        if path.relative_to(ROOT).as_posix() not in lf_files:
            data=data.replace(b"\n",b"\r\n")
        return hashlib.sha256(data).hexdigest()
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def freeze():
    manifest=read(OUT/"freeze.json")
    assert manifest["commit"]==BASE
    for name,digest in manifest["sha256"].items():
        assert sha(ROOT/name)==digest,name

def inputs(level):
    if level in OLD:
        d={"clean":"P1_TEXT_MAIN_NARRATIVE_FULL_106","v1":"P1_TEXT_CONFLICT_106"}.get(level,"P1_TEXT_CHART_STRESS_V2/"+level)
        gold="data/p1_realistic/test_truth.json" if level=="clean" else "results/p1_conflict_v1/test/ground_truth.json"
        return ROOT.parent/d,ROOT/gold
    return TMP/level,NEW/(level+".json")
def metrics(level,scope,arm,rows):
    n=len(rows)
    m=dict(level=level,scope=scope,arm=arm,n=n)
    for f in list(rows[0])[5: list(rows[0]).index("ms")]: m[f]=sum(r[f] for r in rows)
    for f,numer,denom in [("accuracy","correct",n),("criteria_accuracy","criteria_correct",m["criteria"]),
        ("unsupported_rate","unsupported",m["missing"]),("false_exclusion_rate","false_exclusions",m["eligible"]),
        ("review_rate","reviews",n),("unnecessary_review_rate","unnecessary_reviews",n-m["missing"]),
        ("sufficient_accuracy","sufficient_correct",n-m["missing"])]:
        m[f]=m[numer]/denom if denom else ""
    m["mean_ms"]=round(statistics.mean(r["ms"] for r in rows),3)
    m["median_ms"]=round(statistics.median(r["ms"] for r in rows),3)
    return m
