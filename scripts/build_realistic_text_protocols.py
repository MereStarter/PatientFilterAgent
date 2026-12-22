"""Build source-inspired, text-only protocol v2 without changing the frozen P1 set.

These are educational adaptations, not verbatim trial protocols or coverage rules.
The source URLs and exact adaptations are documented in docs/REALISTIC_PROTOCOLS_V2.md.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "protocols_realistic"
AS_OF = "2026-12-15"


def criterion(cid: str, kind: str, category: str, text: str) -> dict:
    return {"criterion_id": cid, "kind": kind, "category": category, "text": text}


SPECS = [
    {
        "protocol_id": "PROTO-TRIAL-HEALTHY-R1",
        "title": "健康志愿者预筛：血压与高血压病史",
        "source_url": "https://clinicaltrials.gov/study/NCT03029806",
        "scope_note": "参考公开健康志愿者方案的年龄、血压和既往病史写法；阈值与附加条款经本项目改编，不是该研究原始入组决定。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄为 25 至 75 周岁（含两端）。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内有可核对日期的血压测量；最近一次收缩压至少 90 且低于 140 mmHg。"),
            criterion("INC-03", "inclusion", "observation", "筛选前 12 个月内有记录的最近一次 BMI 为 18.5 至 35 kg/m²（含两端）。"),
            criterion("EXC-01", "exclusion", "condition", "病历中有任何既往或目前的高血压诊断记录；已结束的诊断仍计入病史，单纯家族史或疑似诊断不计。"),
            criterion("EXC-02", "exclusion", "medication", "筛选前 8 周内仍使用或曾新开具 lisinopril；若已停用，停药至筛选日不足 8 周也命中本排除条件。"),
        ],
    },
    {
        "protocol_id": "PROTO-TRIAL-OBESITY-R1",
        "title": "肥胖干预研究预筛：体重与合并症",
        "source_url": "https://clinicaltrials.gov/study/NCT04184622",
        "scope_note": "参考公开肥胖研究的 BMI 或合并症复合条件；药物洗脱条款参考 NCT03720574，并按可用病历字段改编。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄至少 18 周岁。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内最近一次有日期的 BMI 达到 30 kg/m²；或者 BMI 达到 27 但低于 30 kg/m²，且病历中有已记录的高血压诊断。两种情况满足其一即可。"),
            criterion("EXC-01", "exclusion", "observation", "筛选前 12 个月内最近一次收缩压达到或超过 160 mmHg。"),
            criterion("EXC-02", "exclusion", "medication", "筛选前 12 周内使用过处方减重药物（如 phentermine 或 orlistat），或停药至筛选日尚不足 12 周。"),
        ],
    },
    {
        "protocol_id": "PROTO-TRIAL-HTN-R1",
        "title": "高血压研究预筛：明确诊断与稳定用药",
        "source_url": "https://clinicaltrials.gov/study/NCT02649426",
        "scope_note": "参考公开高血压研究的诊断、筛选血压及稳定用药写法；本项目只检验可见处方时间，不能据此证明剂量稳定或实际服药。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄为 18 至 80 周岁（含两端）。"),
            criterion("INC-02", "inclusion", "condition", "筛选时病历有明确记录、且尚未标记结束的原发性高血压诊断；仅既往病史摘录、家族史或待排诊断不足以满足本条。"),
            criterion("INC-03", "inclusion", "observation", "筛选前 12 个月内最近两次有日期的收缩压记录，其平均值至少 130 且低于 180 mmHg。"),
            criterion("INC-04", "inclusion", "medication", "筛选前至少 4 周已有 lisinopril 处方，且记录中的用药覆盖到筛选日；仅有更早的停用处方不满足。"),
            criterion("EXC-01", "exclusion", "observation", "筛选前 12 个月内最近一次收缩压达到或超过 180 mmHg。"),
        ],
    },
    {
        "protocol_id": "PROTO-MEDICARE-IBT-R1",
        "title": "Medicare 肥胖行为干预患者条件预筛",
        "source_url": "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1",
        "scope_note": "仅参考 CMS NCD 210.12 的 BMI 条件；保险自报仅为患者级线索。不核验受益人资格、服务、医师或场所，不作实际理赔结论。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄至少 18 周岁。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内最近一次有日期的 BMI 至少为 30 kg/m²。"),
            criterion("INC-03", "inclusion", "observation", "筛选前 12 个月内最近一次主要保险调查中患者自报 Medicare；该回答只作为待核验的线索，不代表已确认 Part B 权益。"),
        ],
    },
    {
        "protocol_id": "PROTO-HARD-BP-TREND-R1",
        "title": "重复血压与近期急诊史预筛",
        "source_url": "https://clinicaltrials.gov/study/NCT00455403",
        "scope_note": "借鉴公开代谢综合征研究的血压范围、近期治疗与病史写法；重复测量和急诊排除是项目设计的挑战条件。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄为 40 至 75 周岁（含两端）。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内至少有两次不同日期的收缩压测量；最近两次的平均值至少为 130 且低于 160 mmHg。"),
            criterion("EXC-01", "exclusion", "observation", "筛选前 90 天内任一次有记录的收缩压达到或超过 180 mmHg。"),
            criterion("EXC-02", "exclusion", "temporal", "筛选前 6 个月内有急诊就诊记录；仅在病史中提及既往急诊而无相应就诊日期，不计为近期事件。"),
        ],
    },
    {
        "protocol_id": "PROTO-HARD-METABOLIC-R1",
        "title": "代谢风险与 ACE 抑制剂洗脱期预筛",
        "source_url": "https://clinicaltrials.gov/study/NCT00455403",
        "scope_note": "参考公开代谢综合征研究的复合风险与稳定用药/洗脱写法；本项目以 lisinopril 作为可观察的 ACE 抑制剂示例，不是源研究原文。",
        "criteria": [
            criterion("INC-01", "inclusion", "demographic", "筛选时年龄至少 18 周岁。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内最近一次有日期的 BMI 至少 27 kg/m²，且最近一次收缩压低于 150 mmHg；两项均须满足。"),
            criterion("EXC-01", "exclusion", "condition", "筛选时有明确记录且尚未结束的原发性高血压诊断；仅远期已结束病史不计为当前活动诊断。"),
            criterion("EXC-02", "exclusion", "medication", "筛选时仍有 lisinopril 处方，或最近一次停用距筛选日不足 8 周；完成至少 8 周洗脱者不命中本排除条件。"),
        ],
    },
    {
        "protocol_id": "PROTO-HARD-INSURANCE-R1",
        "title": "Medicare 保险证据与 BMI 趋势预审",
        "source_url": "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1",
        "scope_note": "仅 BMI≥30 条款借鉴 CMS NCD 210.12；BMI 趋势和住院排除是项目合成压力测试，保险自报不证明权益，不作报销判定。",
        "criteria": [
            criterion("INC-01", "inclusion", "observation", "筛选前 12 个月内最近一次主要保险调查中患者自报 Medicare；该回答只作为待核验线索，不代表已确认保险权益。"),
            criterion("INC-02", "inclusion", "observation", "筛选前 12 个月内至少两次不同日期的 BMI 测量，最近一次至少 30 kg/m²，且较前一次未下降。"),
            criterion("EXC-01", "exclusion", "temporal", "筛选前 12 个月内有住院就诊记录；仅转述过去住院史而无日期不足以判定在窗口内。"),
        ],
    },
]


def build() -> list[Path]:
    OUT.mkdir(exist_ok=True)
    paths = []
    for spec in SPECS:
        protocol = {**spec, "version": "2.0-realistic-style", "as_of": AS_OF,
                    "text_only": True,
                    "screening_date_rule": "预筛以 as_of 为筛选日；Medicare 服务日需由申报材料另行提供"}
        path = OUT / f"{protocol['protocol_id']}.json"
        path.write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


if __name__ == "__main__":
    for path in build():
        print(path.relative_to(ROOT))
