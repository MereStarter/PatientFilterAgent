# Medicare PSA 筛查费用申报审查示例

## 这份协议审查什么

[`protocols/claims/PROTO-MEDICARE-PSA-CLAIM-001.json`](../protocols/claims/PROTO-MEDICARE-PSA-CLAIM-001.json) 以**一笔费用申报**为单位，审查 Medicare Part B 的前列腺 PSA 筛查服务。每笔申报均有 `claim_id`、服务日期、HCPCS 服务编码、ICD-10-CM 诊断编码、受益人资格、医嘱、服务完成情况与既往已覆盖筛查记录。规则依据为 [CMS NCD 210.1 v2](https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=268&ncdver=2) 和 [Medicare Claims Processing Manual 第 18 章 §50](https://www.cms.gov/regulations-and-guidance/guidance/manuals/downloads/clm104c18.pdf)。本协议只覆盖 **G0103 PSA 筛查**，不审 G0102 指检或其他服务。

规则包括：G0103、Z12.5、男性、50 岁生日后、服务日有效的 Part B 权益、合格执业者的有记录医嘱及结果管理责任、服务已完成，以及距上次 Medicare 覆盖的 PSA 筛查至少 12 个日历月。月份按 CMS 的“上次筛查月份之后经过至少 11 个月”规则计算。缺少任一关键证据时为 `pending_review`；证据齐备且任一条件不符时为 `ineligible`；全部符合时为 `eligible`。这些是**模拟申报的覆盖规则判定**，不是实际支付、支付金额、医保系统资格查询或正式 Medicare 承包商裁决。

## 数据来源及可复现性

以 P1 固定队列 126 位患者生成 126 笔模拟申报。出生日期、性别来自 Synthea P1 完整病历；服务日期为 `2026-12-15`。服务日有效的 `payer_transitions.csv` 中 `Medicare` / `Dual Eligible` 被显式用作**模拟 Part B 有效假设**，并不能证明真实 Part B 权益。申报编码、医嘱、服务是否提供以及既往筛查日期均由固定规则构造，**不是 Synthea 原始申报或已支付记录**。因此该材料可测试费用审查逻辑，但不能当成现实报销数据。

数据文件位于 `data/p1/claims/`：

| 文件 | 用途 |
|---|---|
| `psa_claims_full.jsonl` | 完整模拟申报；仅供生成真值和审计。 |
| `psa_claims_visible.jsonl` | 审查器可见申报；12 笔故意隐去一项凭证。 |
| `psa_claims_ground_truth.json` | 126 笔独立规则真值，含逐条状态、完整证据裁决和可见证据下的预期裁决。 |
| `psa_claims_missing.json` | 隐去的字段和原值，供审计，不应交给审查器。 |
| `psa_claims_summary.json` | 总量与类别计数。 |

完整证据下有 9 笔符合、117 笔不符合；可见证据下有 9 笔符合、105 笔不符合、12 笔待复核。12 笔缺证据申报使用固定 SHA-256 顺序选定，轮流隐去 Part B 权益、医嘱记录、既往筛查完整性。`true_decision` 指完整模拟证据的判定；`expected` 指审查器仅见可见申报时应给出的三态判定。

Synthea 版本、seed、队列生成和原始病历的复现步骤见 [`P1_DATA_DELIVERY.md`](P1_DATA_DELIVERY.md)。在相同 P1 原始 CSV 和完整病历上运行：

```text
python scripts/build_psa_claim_review.py --db data/p1/ehr_full.sqlite --cohort data/p1/cohort.json --csv-dir <Synthea P1 CSV目录> --outdir <空目录>
```

`scripts/build_psa_claim_review.py` 仅用 Python 标准库。输出目录须为空，以免覆盖人工修改过的真值。

## 与主实验的边界

这份协议采用独立的 `claim_review_v1` 数据格式和 `claim_id` 分析单位。现有 `docs/CONTRACT.md` v0.1、SQLite schema、Agent 与评估器都是**患者级**接口，尚不解析申报字段。因此，本包是数据侧的可复现医保费用审查示例，**尚未接入现有四协议主实验**；其 126 笔不得混入 504 条患者级真值或主实验的指标分母。开发侧接入时需要与三方确认并扩展契约，增加申报输入、证据引用和 `claim_id` 输出。既有 `PROTO-MEDICARE-IBT-001` 仍只是肥胖干预患者条件预筛。
