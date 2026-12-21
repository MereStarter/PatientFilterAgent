# P1 困难集：患者级主实验复测

## 题集边界与数据版本

本困难集是原 P1 的**独立补充测试**，不覆盖原 424 个测试组合。借鉴 [P2 CAB 子集](P2_CAB_DELIVERY.md) 中查询、计算、证据不足三个能力维度，设计了 Synthea 患者级的双测量聚合、时间窗、多编码并集及缺证据题。它没有搬用 CAB 的 MIMIC-IV 病历，也不是 CAB 官方成绩。三份协议是本项目的**合成练习规则**，不等同真实临床试验入组或医保报销决定。

复用 [P1 数据包](P1_DATA_DELIVERY.md) 的同一组完整库与可见库：Synthea **源码提交 `0857400eacbbecc5a67c7d05740efa227d22db39`**、seed `20261220`、参考日 `2026-12-15`。此处“版本”按源码提交固定，而非把本地 jar 的文件名当版本。仍用 20 位开发患者、106 位独立测试患者。完整库 `data/p1/ehr_full.sqlite` 只供独立真值程序使用；S/C/D 只读 `data/p1/ehr.sqlite`。库文件不入 Git，从 P1 文档链接的数据包获取；本困难集没有另造或暗中改动一份 SQLite。

| 协议 | 关键能力 | 测试集完整库合格 / 排除 | 缺关键证据组合 |
|---|---|---:|---:|
| `PROTO-HARD-BP-TREND-001` | 最近两次收缩压平均值、最新血压、急诊时间窗 | 8 / 98 | 12 |
| `PROTO-HARD-METABOLIC-001` | 最新 BMI 与血压、诊断、5 个 lisinopril RxNorm 编码并集 | 63 / 43 | 24 |
| `PROTO-HARD-INSURANCE-001` | 最新自报 Medicare、最近两次 BMI 趋势、住院时间窗 | 11 / 95 | 24 |

每份协议应用于同一 106 人，合计 **318 个患者×协议测试组合**；完整库真值合格 82 个。原 P1 已固定删除部分患者的血压、BMI 或保险调查行；困难集重用这些缺失，按条款映射产生 **60 个资料不足组合**，没有额外删除记录。完整库规则算 `true_decision`，可见库加删减清单算条款状态 `criteria` 与 `evidence_sufficient`。完整病历自然只有一次测量时，“至少两次”条款是 `not_met`；可见库因既有删减导致无法看到该编码时为 `insufficient`。仅有窗外 lisinopril 处方为 `expired`。`scripts/build_p1_hard.py` 独立于 Agent 输出，生成三份协议、队列副本、真值与计数。

保险协议只把 CMS [NCD 210.12](https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1) 的 BMI≥30 患者条件作为背景；“最近两次 BMI 不下降”和住院排除均是项目设计。`Medicare` 只是 Synthea 调查自报，不证明 Part B 权益、合格服务或理赔结果。

## 开发集修正与测试锁定

在正式测试前，先对开发集运行三份协议的 C 组，逐条比对独立真值。由此修正了三处实现语义：

1. `encounter_class=emergency/inpatient` 是字段值，不作诊断术语扩展；完整时间窗查无该类就诊时为 `not_met`。
2. 最近两次数值聚合必须按日期、行号倒序取两条，不能只取最新一条，也不能先按阈值筛选；完整检索仅有一条时为 `not_met`。
3. 仅存在窗外 lisinopril 时，真值与固定 SQL 基线均记 `expired`。

修正后，开发集 20×3＝60 个组合的 Agent C 条款状态与真值 **0 差异**；固定 SQL 在正式测试集与独立真值条款状态也 **0 差异**。之后锁定三份协议、真值和三份共享检索计划，才运行测试集 C/D；没有依据测试错误回头改题或重跑正式测试。

## 正式 S/C/D 结果

S 是单独实现的固定 SQL 基线，C 是无覆盖门 Agent，D 是有覆盖门 Agent。C/D 使用同一份每协议预生成的查询计划，逐例分别调用千问 AI 平台 `qwen3.8-flash`；`LLM_ENABLE_THINKING=false`、裁决温度 `0`。两臂各 998 次逐例模型调用。API 密钥只存在本机 `.env`。

| 组别 | 无依据裁决率 | 错排除率 | 复核率 | 合格 / 排除 / 待复核 | 条款状态错误 |
|---|---:|---:|---:|---:|---:|
| S 固定 SQL | 0/60＝0% | 0/82＝0% | 60/318＝18.87% | 64 / 194 / 60 | 0 |
| C 无覆盖门 Agent | 0/60＝0% | 1/82＝1.22% | 60/318＝18.87% | 63 / 195 / 60 | 5 |
| D 有覆盖门 Agent | 0/60＝0% | 2/82＝2.44% | 60/318＝18.87% | 62 / 196 / 60 | 6 |

三组 954 条输出均通过 `src/eval/harness.py` 格式、条款和覆盖约束校验。全部 11 条 Agent 条款错误都位于血压协议 `INC-02`：**已查到最近两次读数，平均值达到 130 mm[Hg]，模型却给出 `not_met`**。例如患者 `2bdb173c-1493-fe48-98ce-db68a807efec` 的两次读数 133 与 129，平均 131；C/D 均错排除。患者 `145b60e7-65aa-7300-226f-1c4bb3eb43a5` 的两次读数 131 与 129，平均恰为 130；C 判合格、D 判排除。后者是 C/D 唯一的患者级分歧。

D 的 318 个组合**全部回退 0 轮**，所有条款的覆盖账本初次检索即为穷尽。上述 C/D 分歧发生在证据和 SQL 相同、覆盖门没有补查的情况下，属于分别调用模型时的输出不一致，**不能归因于覆盖门**。本困难集揭示了数值裁决的一致性问题，但仍未自然触发覆盖门；不能据此宣称覆盖门提高或降低准确率。固定 SQL 的 0 错误也受益于它直接编码了这三份合成规则，不代表面对未知协议时优于 Agent。与原 P1 的协议、指标分母和样本难度均不同，两次成绩不应直接作显著性比较。

## 交付与复现

- `protocols/PROTO-HARD-*.json`：三份合成练习协议。
- `data/p1_hard/cohort.json`、`ground_truth.json`、`summary.json`：固定队列、独立真值、计数；没有新 SQLite。
- `scripts/build_p1_hard.py`、`run_p1_hard_fixed_sql.py`、`summarize_p1_hard.py`：独立构题、固定 SQL 组、主指标与诊断复算。
- `results/p1_hard_plans/*.json`：C/D 共享的锁定查询计划。
- `results/p1_hard_S_test.jsonl`、`p1_hard_C_test.jsonl`、`p1_hard_D_test.jsonl`：三臂逐例结果；`p1_hard_*_C/D_test.jsonl` 是按协议运行的原始分片。
- `results/summary_p1_hard_SCD_test.json`、`results/results_p1_hard_SCD_test.csv`、`results/p1_hard_criterion_errors.json`：汇总、逐例决定对照、条款错误明细。

取得 P1 数据包并解压到 `data/p1/` 后，可从仓库根目录重建题集与固定 SQL 组：

```text
python scripts/build_p1_hard.py
python scripts/run_p1_hard_fixed_sql.py --db data/p1/ehr.sqlite --cohort data/p1_hard/cohort.json --protocols-dir protocols --split test --out results/p1_hard_S_test.jsonl
python scripts/summarize_p1_hard.py
```

`summarize_p1_hard.py` 只读已保存的 C/D 输出复算，无需模型接口。要重新调用模型，在本机 `.env` 配置接口，将 PowerShell `$env:LLM_ENABLE_THINKING='false'`，然后针对三份 `protocols/PROTO-HARD-*.json`，各运行 `scripts/run_p1_agent.py --db data/p1/ehr.sqlite --cohort data/p1_hard/cohort.json --split test --arm C` 与 `--arm D`；同一协议两臂指定同一个 `--plan-file results/p1_hard_plans/<协议ID>.json`，`--out` 传不同的 JSONL 路径。脚本支持断点继续。重新调用温度为 0 的托管模型也不保证逐字节一致。
