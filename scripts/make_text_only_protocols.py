"""生成 text-only 协议变体（protocols_text/）：条款只有自然语言 text。

与 `protocols/` 的结构化协议相比：
- 删除每条条款的 `time_window` / `predicate` 结构化字段（改由 agent 从 text 解析）；
- 条款文本改写为自然语言，不出现 LOINC/SNOMED/RxNorm 编码（改由术语表落地）；
- 单位用自然写法（mmHg / kg/m2），验证 agent 的单位规范化；
- `protocol_id` 保持不变，便于沿用同一份真值做对照。

输入：protocols/PROTO-TRIAL-{HEALTHY,OBESITY,HTN}-001.json、PROTO-MEDICARE-IBT-001.json
输出：protocols_text/<同名>.json
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    "PROTO-TRIAL-HEALTHY-001.json",
    "PROTO-TRIAL-OBESITY-001.json",
    "PROTO-TRIAL-HTN-001.json",
    "PROTO-MEDICARE-IBT-001.json",
    "PROTO-HARD-BP-TREND-001.json",
    "PROTO-HARD-METABOLIC-001.json",
    "PROTO-HARD-INSURANCE-001.json",
]

TEXT = {
    # --- HEALTHY ---
    ("PROTO-TRIAL-HEALTHY-001", "INC-01"): "截至 2026-12-15 年龄至少 18 岁",
    ("PROTO-TRIAL-HEALTHY-001", "INC-02"): "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 90 mmHg",
    ("PROTO-TRIAL-HEALTHY-001", "INC-03"): "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不高于 140 mmHg",
    ("PROTO-TRIAL-HEALTHY-001", "INC-04"): "2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不低于 18 kg/m2",
    ("PROTO-TRIAL-HEALTHY-001", "INC-05"): "2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不高于 35 kg/m2",
    ("PROTO-TRIAL-HEALTHY-001", "EXC-01"): "截至 2026-12-15，病历中曾记录过原发性高血压的诊断",
    ("PROTO-TRIAL-HEALTHY-001", "EXC-02"): "截至 2026-12-15 年龄超过 75 岁",
    # --- OBESITY ---
    ("PROTO-TRIAL-OBESITY-001", "INC-01"): "截至 2026-12-15 年龄至少 18 岁",
    ("PROTO-TRIAL-OBESITY-001", "INC-02"): "2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不低于 30 kg/m2",
    ("PROTO-TRIAL-OBESITY-001", "EXC-01"): "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 160 mmHg",
    ("PROTO-TRIAL-OBESITY-001", "EXC-02"): "截至 2026-12-15 年龄超过 70 岁",
    # --- HTN ---
    ("PROTO-TRIAL-HTN-001", "INC-01"): "截至 2026-12-15 年龄至少 18 岁",
    ("PROTO-TRIAL-HTN-001", "INC-02"): "截至 2026-12-15，病历中曾记录过原发性高血压的诊断",
    ("PROTO-TRIAL-HTN-001", "INC-03"): "2024-01-01 至 2026-12-15 期间有 lisinopril 的处方记录",
    ("PROTO-TRIAL-HTN-001", "INC-04"): "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 130 mmHg",
    ("PROTO-TRIAL-HTN-001", "EXC-01"): "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 180 mmHg",
    # --- MEDICARE-IBT ---
    ("PROTO-MEDICARE-IBT-001", "INC-01"): "截至 2026-12-15 年龄至少 18 岁",
    ("PROTO-MEDICARE-IBT-001", "INC-02"): "2023-12-15 至 2026-12-15 期间最近一次主要保险调查的回答为 Medicare（患者自报）",
    ("PROTO-MEDICARE-IBT-001", "INC-03"): "2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不低于 30 kg/m2",
    # --- HARD-BP-TREND ---
    ("PROTO-HARD-BP-TREND-001", "INC-01"): "截至 2026-12-15 年龄至少 40 岁",
    ("PROTO-HARD-BP-TREND-001", "INC-02"): "2023-12-15 至 2026-12-15 期间至少有两次数值型收缩压记录（mmHg）；按日期、记录编号从新到旧取最近两次，其算术平均值不低于 130 mmHg",
    ("PROTO-HARD-BP-TREND-001", "EXC-01"): "2023-12-15 至 2026-12-15 期间最新一次数值型收缩压不低于 180 mmHg",
    ("PROTO-HARD-BP-TREND-001", "EXC-02"): "2024-12-15 至 2026-12-15 期间有至少一次急诊就诊记录（就诊类型 encounter_class 为 emergency）",
    # --- HARD-METABOLIC ---
    ("PROTO-HARD-METABOLIC-001", "INC-01"): "截至 2026-12-15 年龄至少 18 岁",
    ("PROTO-HARD-METABOLIC-001", "INC-02"): "2023-12-15 至 2026-12-15 期间最新一次数值型 BMI 不低于 27 kg/m2",
    ("PROTO-HARD-METABOLIC-001", "INC-03"): "2023-12-15 至 2026-12-15 期间最新一次数值型收缩压低于 150 mmHg",
    ("PROTO-HARD-METABOLIC-001", "EXC-01"): "截至 2026-12-15，病历中曾记录过原发性高血压的诊断",
    ("PROTO-HARD-METABOLIC-001", "EXC-02"): "2024-01-01 至 2026-12-15 期间开具过 lisinopril 的处方记录（任一剂型或规格）",
    # --- HARD-INSURANCE ---
    ("PROTO-HARD-INSURANCE-001", "INC-01"): "2023-12-15 至 2026-12-15 期间最近一次主要保险调查的回答为 Medicare（患者自报）",
    ("PROTO-HARD-INSURANCE-001", "INC-02"): "2023-12-15 至 2026-12-15 期间最新一次数值型 BMI 不低于 30 kg/m2",
    ("PROTO-HARD-INSURANCE-001", "INC-03"): "2023-12-15 至 2026-12-15 期间至少有两次数值型 BMI 记录（kg/m2）；按日期、记录编号从新到旧取最近两次，最近一次不低于前一次",
    ("PROTO-HARD-INSURANCE-001", "EXC-01"): "2024-12-15 至 2026-12-15 期间有至少一次住院就诊记录（就诊类型 encounter_class 为 inpatient）",
}


def build() -> int:
    outdir = ROOT / "protocols_text"
    outdir.mkdir(exist_ok=True)
    for name in SOURCES:
        src = json.loads((ROOT / "protocols" / name).read_text(encoding="utf-8"))
        pid = src["protocol_id"]
        criteria = []
        for c in src["criteria"]:
            key = (pid, c["criterion_id"])
            if key not in TEXT:
                raise KeyError(f"missing text-only wording for {key}")
            criteria.append({
                "criterion_id": c["criterion_id"],
                "kind": c["kind"],
                "category": c["category"],
                "text": TEXT[key],
            })
        out = {
            "protocol_id": pid,
            "title": src["title"] + "（text-only 变体）",
            "version": src["version"] + "-text",
            "as_of": "2026-12-15",
            "text_only": True,
            "source_url": src.get("source_url", ""),
            "scope_note": "text-only 变体：条款只有自然语言 text，无 predicate/time_window 结构化字段、无显式编码；"
                          "其余与同 protocol_id 的结构化协议一致。",
            "criteria": criteria,
        }
        (outdir / name).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote protocols_text/{name}: {len(criteria)} criteria")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
