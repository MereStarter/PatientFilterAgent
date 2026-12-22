"""合并文本任务 dev 真值（20 个 development 患者 × 7 份协议 = 140 条）。

- P1 四协议（80 条）：`data/p1_text_dev_complete/text_truth_dev.json`
  （由 `build_p1_text_dev_truth.py` 用 provenance + 可见库重算；完整转写语料下与结构化 dev 真值 0 差异）。
- P1-hard 三协议（60 条）：取自 `data/p1_hard/ground_truth.json` 中 development 20 人的记录。
  完整转写文书写出了可见库的全部行，因此文本可见真值与可见库真值一致。

输出：`data/p1_text_dev_complete/dev_truth_140.json`
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_DIR = ROOT / "data/p1_text_dev_complete"
OUT = TEXT_DIR / "dev_truth_140.json"


def build() -> dict:
    cohort = json.loads((ROOT / "data/p1/cohort.json").read_text(encoding="utf-8"))
    dev = set(cohort["development"])
    p1 = json.loads((TEXT_DIR / "text_truth_dev.json").read_text(encoding="utf-8"))["records"]
    hard_all = json.loads((ROOT / "data/p1_hard/ground_truth.json").read_text(encoding="utf-8"))["records"]
    hard_dev = [r for r in hard_all if r["patient_id"] in dev]
    records = list(p1) + hard_dev
    keys = [(r["patient_id"], r["protocol_id"]) for r in records]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate (patient, protocol) truth records")
    expected = len(dev) * 7
    if len(records) != expected:
        raise ValueError(f"expected {expected} records, got {len(records)}")
    payload = {
        "version": "p1-text-dev-complete-truth-140-v1",
        "derivation": "P1 四协议: data/p1_text_dev_complete/text_truth_dev.json (provenance 重算); "
                      "P1-hard 三协议: data/p1_hard/ground_truth.json 的 development 20 人；"
                      "完整转写语料包含全部可见行，供文本 S/C/D 开发验证；正式文本测试仍需封存测试集。",
        "as_of": "2026-12-15",
        "patient_count": len(dev),
        "protocols": sorted({r["protocol_id"] for r in records}),
        "records": records,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    from collections import Counter
    summary = {"records": len(records),
               "by_protocol": {p: dict(Counter(
                   r["true_decision"] if r["evidence_sufficient"] else "pending_review"
                   for r in records if r["protocol_id"] == p))
                   for p in payload["protocols"]},
               "missing_records": sum(not r["evidence_sufficient"] for r in records)}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return payload


if __name__ == "__main__":
    build()
