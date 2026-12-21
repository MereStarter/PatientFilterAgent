# P1 患者级正式实验结果

## 范围与数据

P1 使用 Synthea 源码提交 [`0857400eacbbecc5a67c7d05740efa227d22db39`](https://github.com/synthetichealth/synthea/commit/0857400eacbbecc5a67c7d05740efa227d22db39)、生成 seed `20261220`、参考日期 `2026-12-15`。固定队列为 126 位患者：开发集 20 位、独立测试集 106 位。四份患者级协议各应用于全部患者，测试集因此有 **424 个患者×协议组合**。Agent 只读 `data/p1/ehr.sqlite` 可见病历；完整库和 `data/p1/ground_truth.json` 仅由数据构建及评估使用。数据生成、删减规则、协议来源和数据库下载见 [P1 数据交付](P1_DATA_DELIVERY.md)。

本次比较：S＝固定 SQL 基线；C＝模型 Agent、无覆盖门；D＝同一模型 Agent、开启覆盖门。C/D 共用每份协议一次生成的拆条、术语落地和 SQL 计划。模型接口是千问 AI 平台的 OpenAI 兼容接口，实际模型标识 `qwen3.8-flash`，`LLM_ENABLE_THINKING=false`，裁决温度为 `0`。API 密钥仅在本机 `.env`，没有进入结果文件。保存的计划见 `results/p1_plans/`。计划生成共 38 次模型调用；下表的调用量只计测试集逐例运行。

## 独立测试集结果

人工真值中，资料不足组合 84 个、真值合格组合 109 个。仓库评估器 `src/eval/harness.py` 对三组的全部 424 条输出均通过格式、条款和覆盖约束校验。

| 组别 | 无依据裁决率 | 错排除率 | 复核率 | 合格 / 排除 / 待复核 | 条款状态与真值差异 |
|---|---:|---:|---:|---:|---:|
| S 固定 SQL | 0/84＝0% | 0/109＝0% | 84/424＝19.81% | 95 / 245 / 84 | 0 |
| C 无覆盖门 Agent | 0/84＝0% | 0/109＝0% | 84/424＝19.81% | 95 / 245 / 84 | 0 |
| D 有覆盖门 Agent | 0/84＝0% | 0/109＝0% | 84/424＝19.81% | 95 / 245 / 84 | 0 |

C 与 D 的患者级决定 **0 处不同**。C/D 在测试集各调用模型 1,773 次；C 消耗 936,167 输入 token、78,217 输出 token，D 消耗 936,167 输入 token、78,110 输出 token。逐例耗时相加分别为约 2,065 秒和 1,866 秒；它是并发任务耗时总和，不是整批运行的墙钟耗时。D 的 424 个组合均记录 **回退 0 轮**，所有条款的覆盖账本在初次检索后已标为穷尽。因此，这批自然样本**没有触发覆盖门**，不能据此宣称覆盖门提高了准确率或降低了风险。三个组别持平也受合成数据和结构化协议范围限制，不能外推为真实临床或报销审查性能。

## 覆盖门机制单独验证

使用开发集的一位健康协议患者，在保存的 `INC-04` BMI 检索 SQL 中故意把 `39156-5` 换为不存在的 `999999`，其余计划和病历不变。无门 C 对该条给出 `insufficient`、`coverage.exhaustive=false`，患者为 `pending_review`；有门 D 检出漏查，按原编码补查后，该条为 `met`、`coverage.exhaustive=true`，患者为 `eligible`。完整输入改动和输出在 `results/p1_coverage_probe.json`；复跑脚本为 `scripts/run_p1_coverage_probe.py`。此验证只说明门在**人为漏查编码**时能补救，不计入上面的 424 条测试指标。C 的探针输出因未穷尽，不满足正式评估器的覆盖契约。

补查时对 `latest` 观察条款保留时间窗、单位、数值型限制，按日期和行号取最新一条，**不预先套用阈值**；否则可能把更早达标的测量误作最新值。该修复及精确编码落地、完整检索后“无记录”判定均已纳入代码，70 项单元测试通过。

## 文件与复算

- `results/p1_S_test.jsonl`：先前的固定 SQL 测试集输出。
- `results/p1_C_test.jsonl`、`results/p1_D_test.jsonl`：本次模型两组逐例输出，各 424 条，含证据、覆盖账本和调用量。
- `results/results_p1_SCD_test.csv`：三组与真值逐例对照，共 1,272 行。
- `results/summary_p1_SCD_test.json`：指标、决定分布、条款差异和调用量。
- `results/p1_plans/*.json`：四份共享检索计划及生成时的模型标识与调用量。
- `results/p1_coverage_probe.json`：开发集单例的故意漏查验证。

从已交付结果复算指标（输出到单独目录，避免覆盖已交付文件）：

```text
python scripts/summarize_p1.py --work results --out <空目录> --split test
```

要重新调用模型，按 [P1 数据交付](P1_DATA_DELIVERY.md) 下载可见 SQLite，在本机 `.env` 配置模型接口和密钥，再对四份协议分别运行 `scripts/run_p1_agent.py` 的 `--arm C` 与 `--arm D`、`--split test`；同一协议两组传入相同的 `--plan-file results/p1_plans/<协议ID>.json`，`--db data/p1/ehr.sqlite`、`--cohort data/p1/cohort.json`。脚本逐例追加保存，可从中断处继续。千问平台可能更新同名服务，重复调用不保证逐字节相同。申报级 PSA 补充材料不并入本次 424 条；患者级 Medicare IBT 是四份协议之一，仅核验病历可见的 BMI 和自报主要保险，不能作为实际报销结论。
