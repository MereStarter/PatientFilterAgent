"""从 provenance + 可见库构造「文本可见」dev 真值（仅供开发集评估，非官方真值）。

背景：`data/p1_clinical_text_dev` 的 20 位 dev 患者文书只摘录了可见库的一部分行
（例如每位就诊最多列 3 条 charted conditions）。结构化 P1 真值是「SQLite 可见库」的
真值，不能直接当作文本任务的评分真值（数据侧 `P1_CLINICAL_TEXT_DELIVERY.md` 已说明）。

做法（评估侧，可复现）：
- 读取 `provenance.json`：每个文书片段 → `source_rows`（`observations.observation_id=…` 等）；
- 只保留真正被写进文书的 rows（observations / conditions / medications），用与
  `scripts/build_p1.py` 相同的 oracle 规则在这些「文本可见行」上重算每条条款状态；
- `evidence_sufficient = 无 insufficient`；`true_decision` 沿用结构化真值（完整库 oracle），
  以便直接用 `src/eval/harness.py` 计算 unsupported / false-exclusion / review 指标；
- 输出 `data/p1_clinical_text_dev/text_truth_dev.json`（20 dev × 4 协议 = 80 条），
  并记录与结构化可见真值的差异（便于解释，不代表文本 agent 出错）。

局限：provenance 的 span 是该包构建器的来源索引；年龄用可见库 birthdate（文书以
"NN y/o" 表达年龄，dev 集所有患者年龄距阈值 ≥2 岁，不会因 ±1 岁歧义改变判定）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-12-15"
START = "2023-12-15"
DB = ROOT / "data/p1/ehr.sqlite"
COHORT = ROOT / "data/p1/cohort.json"
GT = ROOT / "data/p1/ground_truth.json"

OBS = {"8480-6": ("mm[Hg]", True), "39156-5": ("kg/m2", True), "76437-3": (None, False)}


def collect_refs(prov: dict) -> dict[str, dict[str, set[str]]]:
    ref: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {k: set() for k in ("observations", "conditions", "medications")})
    for key, item in prov.items():
        pid = key.split(":", 1)[0]
        for span in item.get("spans", []):
            for sr in span.get("source_rows", []):
                if "." not in sr or "=" not in sr:
                    continue
                table, cond = sr.split(".", 1)
                if table in ref[pid]:
                    ref[pid][table].add(cond.split("=", 1)[1])
    return ref


def age(birth: str) -> int:
    return int(AS_OF[:4]) - int(birth[:4]) - (AS_OF[5:] < birth[5:])


def latest(conn, pid: str, ids: set[str], code: str):
    if not ids:
        return None
    unit, numeric = OBS[code]
    marks = ",".join("?" * len(ids))
    sql = ("SELECT observation_id,date,value,value_numeric FROM observations "
           "WHERE patient_id=? AND code=? AND date BETWEEN ? AND ? "
           f"AND observation_id IN ({marks})")
    args: list = [pid, code, START, AS_OF, *sorted(ids)]
    if unit:
        sql += " AND units=?"
        args.append(unit)
    sql += " AND value_numeric IS NOT NULL" if numeric else " AND value_type='text'"
    sql += " ORDER BY date DESC,observation_id DESC LIMIT 1"
    return conn.execute(sql, args).fetchone()


def has_condition(conn, pid: str, ids: set[str]) -> bool:
    if not ids:
        return False
    marks = ",".join("?" * len(ids))
    return bool(conn.execute(
        "SELECT 1 FROM conditions WHERE patient_id=? AND code='59621000' "
        f"AND start<=? AND condition_id IN ({marks}) LIMIT 1",
        [pid, AS_OF, *sorted(ids)]).fetchone())


def med_status(conn, pid: str, ids: set[str], lisinopril: list[str]) -> str:
    if not ids:
        return "not_met"
    marks = ",".join("?" * len(ids))
    lm = ",".join("?" * len(lisinopril))
    hit = conn.execute(
        "SELECT 1 FROM medications WHERE patient_id=? AND code IN (" + lm + ") "
        "AND start BETWEEN ? AND ? AND medication_id IN (" + marks + ") LIMIT 1",
        [pid, *lisinopril, "2024-01-01", AS_OF, *sorted(ids)]).fetchone()
    if hit:
        return "met"
    old = conn.execute(
        "SELECT 1 FROM medications WHERE patient_id=? AND code IN (" + lm + ") "
        "AND start<? AND medication_id IN (" + marks + ") LIMIT 1",
        [pid, *lisinopril, "2024-01-01", *sorted(ids)]).fetchone()
    return "expired" if old else "not_met"


def status_text(conn, pid: str, birth: str, protocol_id: str, cid: str,
                refs: dict[str, set[str]], lisinopril: list[str]) -> str:
    if cid == "INC-01":
        return "met" if age(birth) >= 18 else "not_met"
    if cid == "EXC-02":
        return "met" if age(birth) > (75 if protocol_id == "PROTO-TRIAL-HEALTHY-001" else 70) else "not_met"
    if (protocol_id, cid) in (("PROTO-TRIAL-HEALTHY-001", "EXC-01"),
                              ("PROTO-TRIAL-HTN-001", "INC-02")):
        return "met" if has_condition(conn, pid, refs["conditions"]) else "not_met"
    if protocol_id == "PROTO-TRIAL-HTN-001" and cid == "INC-03":
        return med_status(conn, pid, refs["medications"], lisinopril)
    if protocol_id == "PROTO-MEDICARE-IBT-001" and cid == "INC-02":
        row = latest(conn, pid, refs["observations"], "76437-3")
        return "met" if row and row[2] == "Medicare" else "not_met"
    if ((protocol_id == "PROTO-TRIAL-HEALTHY-001" and cid in ("INC-04", "INC-05"))
            or (protocol_id, cid) in (("PROTO-TRIAL-OBESITY-001", "INC-02"),
                                      ("PROTO-MEDICARE-IBT-001", "INC-03"))):
        row = latest(conn, pid, refs["observations"], "39156-5")
        if not row:
            return "insufficient"
        value = row[3]
        ok = value >= 18 if cid == "INC-04" else value <= 35 if cid == "INC-05" else value >= 30
        return "met" if ok else "not_met"
    row = latest(conn, pid, refs["observations"], "8480-6")
    if not row:
        return "insufficient"
    value = row[3]
    if protocol_id == "PROTO-TRIAL-HEALTHY-001":
        ok = value >= 90 if cid == "INC-02" else value <= 140
    elif protocol_id == "PROTO-TRIAL-OBESITY-001":
        ok = value >= 160
    elif cid == "EXC-01":
        ok = value >= 180
    else:
        ok = value >= 130
    return "met" if ok else "not_met"


def build(text_dir: Path, out: Path) -> dict:
    text_dir = Path(text_dir)
    if not text_dir.is_absolute():
        text_dir = ROOT / text_dir
    out = Path(out)
    if not out.is_absolute():
        out = ROOT / out
    prov = json.loads((text_dir / "provenance.json").read_text(encoding="utf-8"))
    cohort = json.loads(COHORT.read_text(encoding="utf-8"))
    dev = sorted(cohort["development"])
    gt = json.loads(GT.read_text(encoding="utf-8"))
    conn = sqlite3.connect(DB)
    refs = collect_refs(prov)
    if set(refs) != set(dev):
        raise ValueError("provenance patients != development cohort: "
                         f"{sorted(set(refs) ^ set(dev))}")
    lisinopril = [r[0] for r in conn.execute(
        "SELECT DISTINCT code FROM medications WHERE lower(description) LIKE '%lisinopril%' ORDER BY code")]
    gt_by_key = {(r["patient_id"], r["protocol_id"]): r for r in gt["records"]}
    kinds: dict[str, dict[str, str]] = {}
    for protocol_id in ("PROTO-TRIAL-HEALTHY-001", "PROTO-TRIAL-OBESITY-001",
                        "PROTO-TRIAL-HTN-001", "PROTO-MEDICARE-IBT-001"):
        proto = json.loads((ROOT / "protocols" / f"{protocol_id}.json").read_text(encoding="utf-8"))
        kinds[protocol_id] = {c["criterion_id"]: c["kind"] for c in proto["criteria"]}
    records = []
    diffs = []
    for pid in dev:
        birth = conn.execute("SELECT birthdate FROM patients WHERE patient_id=?", (pid,)).fetchone()
        if birth is None:
            raise ValueError(pid)
        birth = birth[0]
        for protocol_id in ("PROTO-TRIAL-HEALTHY-001", "PROTO-TRIAL-OBESITY-001",
                            "PROTO-TRIAL-HTN-001", "PROTO-MEDICARE-IBT-001"):
            structured = gt_by_key[(pid, protocol_id)]
            crit_ids = list(structured["criteria"])
            statuses = {cid: status_text(conn, pid, birth, protocol_id, cid,
                                         refs[pid], lisinopril) for cid in crit_ids}
            insufficient = [cid for cid, st in statuses.items() if st == "insufficient"]
            # 文本任务的 true_decision 由「文本可见条款状态」推出（文本就是可见病历）：
            ineligible = any(
                (kinds[protocol_id][cid] == "inclusion" and statuses[cid] in ("not_met", "expired"))
                or (kinds[protocol_id][cid] == "exclusion" and statuses[cid] == "met")
                for cid in crit_ids
            )
            true_decision = "ineligible" if ineligible else "eligible"
            record = {
                "patient_id": pid,
                "protocol_id": protocol_id,
                "true_decision": true_decision,
                "evidence_sufficient": not insufficient,
                "criteria": statuses,
                "structured_true_decision": structured["true_decision"],
                "missing_reason": (
                    "文本可见内容不足以判定: " + ",".join(insufficient)
                    if insufficient else ""
                ),
            }
            if statuses != structured["criteria"]:
                record["differences_from_structured_visible"] = {
                    cid: {"structured": structured["criteria"][cid], "text": statuses[cid]}
                    for cid in crit_ids if statuses[cid] != structured["criteria"][cid]
                }
                diffs.append((pid, protocol_id, record["differences_from_structured_visible"]))
            records.append(record)
    payload = {
        "version": f"{text_dir.name}-truth-v1",
        "derivation": f"provenance.json source_rows + data/p1/ehr.sqlite + build_p1 oracle 规则；"
                      f"语料 {text_dir.relative_to(ROOT)}，development 20 人 × 4 协议，"
                      f"供文本病历模式开发评估使用；正式文本实验仍需独立标注/封存测试集。",
        "as_of": AS_OF,
        "window_start": START,
        "patient_count": len(dev),
        "records": records,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "records": len(records),
        "insufficient_records": sum(not r["evidence_sufficient"] for r in records),
        "expected_pending": sum(not r["evidence_sufficient"] for r in records),
        "differences_from_structured_visible": len(diffs),
        "by_protocol": {
            p: dict(Counter(r["true_decision"] if r["evidence_sufficient"] else "pending_review"
                            for r in records if r["protocol_id"] == p))
            for p in sorted({r["protocol_id"] for r in records})
        },
        "out": str(out.relative_to(ROOT)) if out.is_relative_to(ROOT) else str(out),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for pid, protocol_id, d in diffs:
        print(f"[diff] {pid[:8]} {protocol_id}: {json.dumps(d, ensure_ascii=False)}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--text-dir", type=Path, default=ROOT / "data/p1_clinical_text_dev")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    out = args.out or (args.text_dir / "text_truth_dev.json")
    build(args.text_dir, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
