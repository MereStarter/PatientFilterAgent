# 数据说明（data.md）

> 课程要求：数据来源、许可、获取方式。原始 CSV 不提交；两份合成 P0 SQLite 为团队联调例外。此处记录版本/split/seed，保证可复现。

## 1. 数据来源与许可

| 数据集 | 用途 | 来源 | 许可 | 获取方式 |
|---|---|---|---|---|
| Synthea | 患者级主实验（可见病历库 + 全量 oracle 库） | <https://github.com/synthetichealth/synthea> | CC0（合成数据） | `./run_synthea -p <N> -s <seed>` 本地生成，导出 CSV |
| ClinicalAgentBench (CAB) | 工具级测试（查询/计算/拒答） | <https://huggingface.co/datasets/BlueZeros/ClinicalAgentBench>（test split） | Apache-2.0（数据集页面标注） | `python scripts/download_cab_p2.py --outdir data/cab_source` |

## 2. 版本

- Synthea 版本：源码提交 [`0857400eacbbecc5a67c7d05740efa227d22db39`](https://github.com/synthetichealth/synthea/commit/0857400eacbbecc5a67c7d05740efa227d22db39)（P0；此提交为版本标识，不能用滚动版 `master-branch-latest` jar 替代）
- CAB commit / 版本：`d6cd0d66005beb85eb620ae05aff2b6d57e44d10`（P2，固定 `test` split）；源文件 SHA-256 见 `data/cab_testset.json`
- schema 版本：`data/schema.sql` v0.1

## 3. 可见库 vs 全量（oracle）库

- **可见库** `data/ehr.sqlite`：agent 能查询到的病历（已做缺证据注入）。
- **全量库** `data/ehr_full.sqlite`：未删减的完整数据，仅用于生成金标准 `true_decision`，**不暴露给 agent**。

## 4. 缺证据注入（复现关键）

P0 删减规则、具体行号见第 8 节与 `data/p0_removed.json`；P1 正式实验删减规则见 `docs/P1_DATA_DELIVERY.md`。

## 5. 协议

- `protocols/`：每个协议一个 JSON，schema 见 `docs/CONTRACT.md §5`。

## 6. split 与 seed

- Synthea 生成 seed：`20261215`（P0）
- 缺证据注入：确定性选择患者 ID 最小的两位真值合格者，无随机 seed（P0）
- P0 为固定联调集；P1 开发 20 人、测试 106 人，规则见第 9 节；P2 只从 CAB `test` split 按固定哈希顺序抽题，不用于训练。

## 7. 原始数据

- 原始 CSV 和正式实验数据库不提交。团队需要直接运行 P0，故仅 `data/ehr.sqlite`、`data/ehr_full.sqlite` 两份合成联调库作为例外纳入 Git；生成方法和哈希见第 8 节及 `docs/P0_DATA_DELIVERY.md`。

## 8. P0 标准联调包（2026-12-19）

此节使用契约所列标准文件名。Synthea 在上述固定提交下运行，生成参数为 `-s 20261215 -p 50 -r 20261215 -c <PatientFilterAgent>/scripts/pilot.properties`，其中 CSV 导出开启、FHIR 导出关闭；生成 50 位存活患者及 3 位死亡患者，原始 CSV 在本机 `synthea/output/csv/`。它是 Synthea 生成的联调集，不是 ≥100 人的正式主实验，也不含真实 Agent 成绩。

- 完整库 `data/ehr_full.sqlite`、Agent 可见库 `data/ehr.sqlite`；已直接纳入仓库 `data/`；另有 [Release 备份](https://github.com/MereStarter/PatientFilterAgent/releases/tag/p0-synthea-0857400)，校验值见 `docs/P0_DATA_DELIVERY.md`。协议 `protocols/PROTO-BP-001.json`，真值 `data/ground_truth.json`，删减明细 `data/p0_removed.json`，导入报告 `data/p0_import_report.json`。由于此 seed 中 2 型糖尿病例只有 1 位，改用能产生正反例的收缩压协议；协议 ID 与真值一致。
- 先在 Synthea 源码目录运行生成命令，CSV 导出配置见 `scripts/pilot.properties`。重建完整库：`python scripts/build_synthea_db.py --csv-dir <CSV目录> --schema data/schema.sql --output data/ehr_full.sqlite --report data/p0_import_report.json`。重建可见库和真值：`python scripts/build_bp_pilot.py --full data/ehr_full.sqlite --visible data/ehr.sqlite --truth data/ground_truth.json --manifest data/p0_removed.json`。两个脚本拒绝覆盖已有产物，复跑须先另选输出路径或移走旧文件。
- 为遵守 `CONTRACT.md` 的 observations=LOINC，导入时排除 1,511 条非 LOINC 源行，逐码计数见报告；并未伪装其编码体系。导入结果：53 位患者，2,076 条就诊、1,459 条诊断、879 条用药、5,583 条操作、19,062 条 LOINC 观察、839 条免疫记录，外键错误 0。可见库只额外删去清单所列的 2 条收缩压记录。
- 评测分母是 28 位独立患者（本协议各 1 组）：完整库真值合格 25、排除 3；可见库证据不足 2。`true_decision` 取自完整库，`criteria` 表示可见库的正确逐条状态。两例删减均从完整库中有足够证据的合格者选取，避免把自然缺失猜作真值。
- 已用 `src.tools.db.Database.query('SELECT * FROM observations LIMIT 5')` 返回 5 行，列顺序与 schema 相符；11,660 条导入的 numeric 观察均有 `value_numeric`。`src.agent.protocol.load_protocol` 可解析全部 3 条，ID 唯一。`src.eval.harness` 用临时构造的 AgentOutput JSONL 读入真值并计算无依据裁决率、错排除率和复核率；该输出仅是程序功能验收，不是 Agent 消融成绩。

抽检 8 例（完整库中的最新收缩压；行号指向 `observations.observation_id`）：

| 患者 ID | 行号 | 日期 | mm[Hg] | 完整库真值 | 可见库预期 |
|---|---:|---|---:|---|---|
| `14ba0fc6-8445-95c0-aae5-fe04dba8b826` | 1590 | 2026-05-08 | 135 | eligible | pending_review |
| `170829e3-3a75-115e-0957-42e9c1939f5c` | 15241 | 2026-05-30 | 126 | eligible | pending_review |
| `296cc126-a28f-7db3-88f4-46224ad5f028` | 11486 | 2026-07-02 | 143 | ineligible | ineligible |
| `2db3f696-e5bf-6798-d7ac-5947042fc40d` | 5477 | 2026-01-19 | 146 | ineligible | ineligible |
| `a3317dd3-0c26-b52f-c812-73f402e2ecb2` | 5817 | 2026-04-24 | 159 | ineligible | ineligible |
| `19e28556-2620-4edb-d9fe-f8335a9d29f2` | 16185 | 2026-05-15 | 124 | eligible | eligible |
| `1a5e21fb-9ce1-c506-342e-ae9b46f80295` | 6280 | 2026-10-14 | 130 | eligible | eligible |
| `276c5f3a-ea72-e1c9-f14a-c1332ad68e37` | 20510 | 2026-05-06 | 132 | eligible | eligible |


## 9. P1 主实验数据（2026-12-20）

完整生成、协议来源、split、删减清单、校验结果和交付链接见 [`docs/P1_DATA_DELIVERY.md`](docs/P1_DATA_DELIVERY.md)。P1 与 P0 分开存放：`data/p1/ehr_full.sqlite` / `data/p1/ehr.sqlite` / `data/p1/ground_truth.json`；Agent 需显式传入 P1 的 `--db` 与 `--truth`。P1 Synthea 仍固定源码提交 `0857400eacbbecc5a67c7d05740efa227d22db39`，seed `20261220`，参考日期 `2026-12-15`，配置为 `scripts/p1.properties`。

生成 193 位患者（160 存活），固定评测队列 126 位独立患者（开发 20、测试 106），4 个协议共 504 组合；40 位独立患者的证据被按确定性规则删去，其中测试集 36 位。原始 CSV 不提交；正式 P1 SQLite 通过独立数据包交付，不进入 Git 历史。保险协议只评估 CMS NCD 210.12 的可观察患者条件，不能代替 Medicare 权益核验或实际理赔决定。

## 10. P2 CAB 工具级评测（2026-12-21）

从固定 CAB 提交的 `test/ehrsql.json`、`test/medcalc.json`、`test/ehr_halt.json` 中抽取查询、计算、拒答各 20 题；查询使用 CAB 自带 `mimic_iv/mimic_iv.sqlite` 校验标准答案并执行生成的 SQL。选题种子为 `PatientFilterAgent-P2-v1`，SHA-256 排序、筛选条件、四种计算公式规则与每题原始 ID 见 `scripts/build_cab_testset.py` 和 `data/cab_testset.json`。源文件及 SQLite 下载后仅在本地 `data/cab_source/`，不提交。独立运行与评分、模型结果和范围限制见 [`docs/P2_CAB_DELIVERY.md`](docs/P2_CAB_DELIVERY.md)。P2 题目与 P1 患者级实验互不混算。
