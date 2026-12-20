# P1 主实验数据交接

## 范围和来源

P1 是独立于 P0 的患者级主实验数据。病历来自 [Synthea](https://github.com/synthetichealth/synthea) 源码提交 [`0857400eacbbecc5a67c7d05740efa227d22db39`](https://github.com/synthetichealth/synthea/commit/0857400eacbbecc5a67c7d05740efa227d22db39)，生成 seed `20261220`、参考日期 `2026-12-15`、目标存活人数 `160`，配置为 [`scripts/p1.properties`](../scripts/p1.properties)。生成 CSV 有 193 位患者（160 位存活、33 位死亡）。原始 CSV 不入库。

**固定评测队列：126 位独立患者。**从存活成年人中，只取完整库在 `2023-12-15` 至 `2026-12-15` 均有数值型收缩压（LOINC `8480-6`）、数值型 BMI（`39156-5`）和主要保险调查文本（`76437-3`）的患者。以 `SHA-256("P1-20261220:" + patient_id)` 排序，前 20 位为开发集，其余 106 位为测试集。这个完整证据筛选避免把完整库里的自然缺失猜成已知真值；它也意味着队列偏向有近期就诊者。

| 协议 | 领域 | 完整库合格 / 排除 | 测试集合格 | 来源与适用范围 |
|---|---|---:|---:|---|
| `PROTO-TRIAL-HEALTHY-001` | 临床研究健康志愿者 | 77 / 49 | 62 | 选取[公开试验方案 NCT05201794](https://cdn.clinicaltrials.gov/large-docs/94/NCT05201794/Prot_000.pdf)中可观察的血压、BMI 范围，另加本项目的已记录高血压排除；不是该试验完整入组判断。 |
| `PROTO-TRIAL-OBESITY-001` | 临床研究肥胖干预 | 31 / 95 | 29 | 选取[公开试验方案 NCT04605861](https://cdn.clinicaltrials.gov/large-docs/61/NCT04605861/Prot_SAP_000.pdf)中可观察的年龄、BMI 和血压条件；未覆盖同意、妊娠及其他条款。 |
| `PROTO-TRIAL-HTN-001` | 临床研究高血压用药 | 4 / 122 | 4 | 以[公开高血压研究 NCT05292469](https://clinicaltrials.gov/study/NCT05292469)为领域背景；lisinopril 处方条件由本项目设计。阳性仅 4 例，单协议错排除率不稳定。 |
| `PROTO-MEDICARE-IBT-001` | 美国 Medicare 肥胖行为干预患者条件预筛 | 17 / 109 | 14 | [CMS NCD 210.12，版本 1](https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1)，生效 2011-11-29；只检查 BMI≥30 与 Synthea 自报主要保险。**不是 Part A/B 权益核验或实际报销结论。** |

保险协议的 `true_decision` 指上述**有限患者条件是否满足**。CMS 的原政策还涉及受益人资格、清醒能力、服务内容、合格提供者及初级保健场所，这些没有被本库完整证明，实际理赔必须另行核验。队列内 30 位最新调查回答 Medicare 的患者，在原始 `payer_transitions.csv` 中均能找到基准日有效的 Medicare payer 记录；另有 2 位有 payer 记录但调查未回答 Medicare。Agent 只查询可见库中的调查证据。四个协议均为预筛能力评测，不生成真实临床或保险决定。

## 交付文件

- `data/p1/ehr_full.sqlite`：完整 oracle 病历；`data/p1/ehr.sqlite`：可见病历。Agent **只能**传入后者。两库通过 [P1 Release 数据包](https://github.com/MereStarter/PatientFilterAgent/releases/download/p1-synthea-0857400-seed20261220/P1_Synthea_0857400_seed20261220.zip) 交付，不进入 Git 历史。压缩包 15,391,901 字节，SHA-256 `390bce9182a51aca10ec75ab2ce319b27059a236cfc1fee2385867f621db3352`；完整库 SHA-256 `5e4e2f8bcc6b9e42239bbddb70774746f6be9ad5dbb92e21d9909537ad3ad12d`，可见库 SHA-256 `ddd460c41d7cc379ef2d496326287ebf6bc4f8c79dd590702aac1cddc292e81e`。
- `data/p1/ground_truth.json`：126 × 4 = **504** 条患者×协议真值。完整库合格 129 条；测试集合格 109 条。`true_decision` 从完整库的独立规则程序计算，`criteria` 是可见库应呈现的条款状态。
- `data/p1/cohort.json`：固定开发/测试患者 ID；`data/p1/removed.json`：逐行删减清单；`data/p1/summary.json`：计数；`data/p1/import_report.json`：导入计数与非 LOINC 过滤记录。
- `data/terminology.csv` 和 `data/synonyms.json`：从完整库导出 998 个编码的术语表；人工核对本组协议使用的 LOINC、SNOMED-CT、RxNorm 中文同义词。Agent 的术语工具读取 JSON 同义词文件。
- `protocols/PROTO-*.json`：四份协议，均采用 `CONTRACT.md §5` 格式；[`scripts/build_p1.py`](../scripts/build_p1.py) 是独立真值、分割和缺证据构建程序。

## 缺证据设计和验收

从测试集固定选 12 位删去窗口内全部收缩压、另 12 位删去全部 BMI、另 12 位删去全部主要保险调查；开发集另选 4 位删去收缩压。合计 **40 位独立患者**（测试集 36 位），删去 **123 行**观察记录，影响 **96 条**患者×协议组合。每条删减记录含患者 ID、原始 `observation_id`、编码、日期和值。可见库中，这 40 位患者对应编码在时间窗内的行数均为 0；完整库保持不变。用药时间窗在可见真值中另产生 4 条 `expired` 状态。

本地验收：两库 `integrity_check=ok`、`foreign_key_check` 无错误；完整库与可见库观察行数差恰为 123；所有 504 条均与 4 份协议的 criterion ID 对齐；独立 SQL 复核患者级真值 0 不一致。指标分母固定为 126 位患者或 504 条患者×协议组合，报告时须注明；测试集独立患者 106、缺证据患者 36。用仅供验收的 oracle 夹具运行 harness 得到 `n=504, N_miss=96, N_elig=129`；夹具结果不是实际 Agent 成绩。

## 复现

在 Synthea 上述固定提交的源码根目录运行（Windows 用 `run_synthea.bat`）：

```text
run_synthea -s 20261220 -p 160 -r 20261215 -c <PatientFilterAgent绝对路径>/scripts/p1.properties
```

然后从本仓库根目录运行，旧产物须先移走或指定新路径：

```text
python scripts/build_synthea_db.py --csv-dir <Synthea源码目录>/output_p1_20261220/csv --schema data/schema.sql --output data/p1/ehr_full.sqlite --report data/p1/import_report.json
python scripts/build_p1.py --full data/p1/ehr_full.sqlite --outdir data/p1 --protocols-dir protocols
```

`scripts/build_p1.py` 在 `data/p1/` 中生成真值、split、删减清单、术语与同义词；仓库根目录 `data/terminology.csv`、`data/synonyms.json` 是供 Agent 直接使用的副本。Agent 运行时须显式指定 `--db data/p1/ehr.sqlite --truth data/p1/ground_truth.json`，不能混用 P0 的根目录库或真值。固定 SQL S 臂目前只实现了 P0 协议；P1 新协议的该臂需开发侧另加规则处理器。


## 原始行抽检

以下 5 例由完整库的具体行及可见库删减结果人工核对；行号可直接用 `SELECT * FROM <表> WHERE <主键>=...` 复查：

| 患者 ID | 协议/情况 | 原始行与核对结论 |
|---|---|---|
| `0d49acc5-6834-756a-bb92-ca9a21103254` | Medicare 患者条件合格 | `observations.observation_id=21325` 为 2026-06-15 自报 Medicare；`21310` 的 BMI 为 30.3，均在窗口内。 |
| `02bc2eec-59bc-ef10-66c6-06b3a634e342` | Medicare 患者条件排除 | `observations.observation_id=32876` 最新保险回答是 Private insurance，虽 `32849` 的 BMI 为 30.4，保险条款仍不满足。 |
| `15bda93e-8fe4-d6bb-2e2c-063f97e232f2` | 健康志愿者排除 | `conditions.condition_id=1856` 记录原发性高血压，触发 `EXC-01=met`。 |
| `00b0e0d4-2bd1-bcaa-153c-468f45ccb7ea` | 肥胖研究待复核 | 完整库 `observations.observation_id=14902` 的 BMI 为 30.2；可见库删除了此患者窗口内全部 BMI 行，`INC-02=insufficient`。 |
| `20919ab9-abba-d859-1152-e01116610d4e` | 用药时间窗过期 | `medications.medication_id=3310` 的 lisinopril 处方始于 2007-02-14；窗口从 2024-01-01 开始，`INC-03=expired`。 |

## 补充：Medicare 费用申报审查

另交付 [`PSA_CLAIM_REVIEW.md`](PSA_CLAIM_REVIEW.md) 所述的 G0103 前列腺 PSA 筛查费用申报审查示例。它以 `claim_id` 为单位，含模拟申报字段、可见/完整证据、独立真值和缺证据案例。其数据格式为 `claim_review_v1`，**不属于上文四个患者级协议的 504 条主实验真值**，也未接入现有患者级 Agent；当前仅供数据侧交付和后续接口扩展。
