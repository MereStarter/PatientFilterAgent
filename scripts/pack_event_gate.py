"""Package the seven synthetic text sets and frozen outputs on the generating workstation."""
from collections import defaultdict
import hashlib
import json
import lzma
import re
import sqlite3

from run_event_gate import ROOT, OLD, STRESS, OUT, SETS, read, sha, write

BUNDLE = ROOT / "data/event_gate_v3"
SENSITIVE = re.compile(rb"(?i)(?:sk-ws-|sk-[a-z0-9_-]{32,}|github_pat_|gh[pousr]_[a-z0-9]{30,}|"
                       rb"-----BEGIN [\w ]*PRIVATE KEY|LLM_API_KEY\s*=|[a-z]:[\\/]+users[\\/]+)")


def check(buf):
    if SENSITIVE.search(buf):
        raise ValueError("Possible secret or local path in package")


def main():
    BUNDLE.mkdir(parents=True, exist_ok=True)
    manifest = {"sets":{}, "format":1}
    groups = defaultdict(list)
    for name,(directory,truth,_) in SETS.items():
        if name in ("light","heavy","split"):
            hashes = read(STRESS/name/"manifest.json")
        else:
            hashes = {d["path"]:d["sha256"] for d in read(directory/"manifest.json")["notes"]}
        assert len(hashes)==read(OUT/name/"summary.json")["documents"]
        for path,digest in hashes.items():
            groups[path,digest].append(name)
        manifest["sets"][name] = {"documents":len(hashes),"truth":truth.relative_to(ROOT).as_posix()}
    docs = BUNDLE/"notes.jsonl.xz"
    with lzma.open(docs,"wb",preset=2) as dest:
        for (path,digest), names in sorted(groups.items()):
            buf = (SETS[names[0]][0]/path).read_bytes()
            check(buf)
            assert hashlib.sha256(buf).hexdigest()==digest
            dest.write((json.dumps({"path":path,"sets":names,"sha256":digest,"text":buf.decode("utf8")},
                        ensure_ascii=False,separators=(",",":"))+"\n").encode("utf8"))
    manifest.update(unique_documents=len(groups),notes_sha256=sha(docs))
    print("Chart records",len(groups),docs.stat().st_size,flush=True)
    dbpath=OLD/"text_main_ce8b789/terminology_only.sqlite"
    assert sha(dbpath)==read(ROOT/"results/conflict_gate_test/summary.json")["terminology_sha256"]
    with sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True) as db:
        terms=db.execute("SELECT code,description,code_system FROM terminology ORDER BY rowid").fetchall()
    write(BUNDLE/"terminology.json", terms)
    manifest["terms"]=len(terms)
    for level,entry in manifest["sets"].items():
        source=OUT/level/"outputs.jsonl"
        packed=source.with_suffix(".jsonl.xz")
        with source.open("rb") as f,lzma.open(packed,"wb",preset=1) as dest:
            for block in iter(lambda:f.read(1<<20),b""):
                check(block)
                dest.write(block)
        with lzma.open(packed,"rb") as f:
            assert hashlib.file_digest(f,"sha256").hexdigest()==sha(source)
        entry.update(archive_sha256=sha(packed),outputs_sha256=sha(source))
        print(level, packed.stat().st_size, flush=True)
    write(BUNDLE/"manifest.json",manifest)


if __name__=="__main__":
    main()
