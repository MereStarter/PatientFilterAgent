"""Verify, extract, or rerun the published synthetic notes experiment offline."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import lzma
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile

from run_event_gate import (ARMS, ROOT, OUT, Database, Terminology, Offline, get_plan,
                            init, patient, key, signature, audit, assess, load_outputs,
                            load_protocol, load_synonyms, patch, read, sha, write)

BUNDLE = ROOT/"data/event_gate_v3"


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def unpack(manifest, names, dest):
    archive = BUNDLE/"notes.jsonl.xz"
    require(sha(archive)==manifest["notes_sha256"], "Notes archive checksum mismatch")
    seen = set()
    counts = Counter()
    with lzma.open(archive,"rt",encoding="utf8") as f:
        for n,line in enumerate(f,1):
            item = json.loads(line)
            path = PurePosixPath(item["path"])
            require(re.fullmatch(r"(notes|registration)/[a-f0-9-]{36}/[A-Za-z0-9_.-]+\.txt",
                                 path.as_posix()), "Invalid document path")
            buf = item["text"].encode("utf8")
            require(hashlib.sha256(buf).hexdigest()==item["sha256"], f"Invalid content for {path}")
            for name in item["sets"]:
                require(name in manifest["sets"] and (name,path) not in seen,"Unknown or duplicate document")
                seen.add((name,path))
                counts[name]+=1
                if dest and name in names:
                    target=dest/name/path
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with target.open("xb") as out:
                        out.write(buf)
    require(n==manifest["unique_documents"],"Archive length mismatch")
    require(counts=={k:v["documents"] for k,v in manifest["sets"].items()},"Incomplete dataset")
    print("Verified chart counts",dict(counts),flush=True)


def restore_archive(level, info, target):
    packed=OUT/level/"outputs.jsonl.xz"
    require(sha(packed)==info["archive_sha256"], f"{level}: bad archive checksum")
    with lzma.open(packed,"rb") as source, target.open("wb") as out:
        shutil.copyfileobj(source,out)
    require(sha(target)==info["outputs_sha256"], f"{level}: bad output checksum")


def collect(rows,stats,r):
    a,k=r["arm"],key(r)
    require(k not in rows[a] and not r["trace"]["llm_extraction"],"Duplicate or unexpected inference")
    stats[a].update(audit(r)[0])
    rows[a][k]=signature(r)


def check(level, outputs, labels, ref, rows, stats):
    report=assess(outputs,labels,ref,stats,rows)
    original=read(OUT/level/"summary.json")
    require(report["scores"]==original["scores"] and report["paired"]==original["paired"],
            f"{level}: metrics differ from original")
    for r in load_outputs(ref/"outputs.jsonl"):
        require(rows[r["arm"]][key(r)]==signature(r),f"{level}: decision or criterion mismatch")
    write(outputs/"summary.json",report)
    print(level, {a:s["correct"] for a,s in report["scores"].items()}, flush=True)


def main():
    if not __debug__:
        raise SystemExit("Use Python without -O to enable experiment checks")
    manifest=read(BUNDLE/"manifest.json")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("levels",nargs="+",choices=sorted(manifest["sets"])+["all"])
    parser.add_argument("--workers",type=int,default=4)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-only",action="store_true",help="score the archived predictions")
    modes.add_argument("--unpack-only",action="store_true",help="extract the selected TXT files")
    args=parser.parse_args()
    names=list(manifest["sets"]) if "all" in args.levels else list(dict.fromkeys(args.levels))
    tmp=ROOT/"results/tmp"
    tmp.mkdir(parents=True,exist_ok=True)
    base=Path(tempfile.mkdtemp(dir=tmp,prefix="replay-"))
    print("Workspace:",base,flush=True)
    unpack(manifest,names,None if args.verify_only else base/"charts")
    if args.unpack_only:
        return
    db=base/"terms.sqlite"
    terms=read(BUNDLE/"terminology.json")
    require(len(terms)==manifest["terms"],"Incomplete terminology")
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE terminology(code TEXT,description TEXT,code_system TEXT)")
        con.executemany("INSERT INTO terminology VALUES(?,?,?)",terms)
    terminology=Terminology(Database(str(db)),synonyms=load_synonyms(str(ROOT/"data/synonyms.json")))
    cache=ROOT/"results/optimized_ef0c9b7_qwen/plans"
    with patch("scripts.run_text_scd_dev.LLMClient",Offline):
        plans={p.stem:get_plan(p,load_protocol(ROOT/"protocols_realistic"/p.name),terminology)
               for p in sorted(cache.glob("PROTO-*.json"))}
    require(len(plans)==7,"Expected seven cached plans")
    with ProcessPoolExecutor(args.workers,initializer=init,initargs=(plans,terminology)) as pool:
        for level in names:
            info=manifest["sets"][level]
            labels=ROOT/info["truth"]
            work=base/level
            work.mkdir()
            stats={a:Counter() for a in ARMS}
            rows={a:{} for a in ARMS}
            with tempfile.TemporaryDirectory(dir=base) as tmpdir:
                ref=Path(tmpdir)
                restore_archive(level,info,ref/"outputs.jsonl")
                if args.verify_only:
                    for r in load_outputs(ref/"outputs.jsonl"):
                        collect(rows,stats,r)
                    check(level,ref,labels,ref,rows,stats)
                    for file in ("paired.csv","summary.json"):
                        shutil.copyfile(ref/file,work/file)
                else:
                    charts=base/"charts"/level
                    ids=sorted(p.name for p in (charts/"notes").iterdir() if p.is_dir())
                    with (work/"outputs.jsonl").open("w",encoding="utf8") as out:
                        for batch,_ in pool.map(patient,[(charts,p) for p in ids]):
                            for r in batch:
                                collect(rows,stats,r)
                                out.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")
                    check(level,work,labels,ref,rows,stats)


if __name__=="__main__":
    main()
