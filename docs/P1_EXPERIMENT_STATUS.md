# P1 实验进度与固定 SQL 基线

## 当前状态

P1 数据和四份患者级协议均已交付。已在可见库 `data/p1/ehr.sqlite` 上完成 **S 臂（固定 SQL）** 的 126 位患者 × 4 份协议 = 504 条运行，并单独报告 106 位测试患者 × 4 = 424 条结果；D/C 两臂尚未完成，不能声称覆盖门已有 P1 实验效果。仓库现有运行环境无 `.env` 或 `LLM_API_KEY` / `BAILIAN_API_KEY`，因此真实模型运行需要实验团队配置可用的模型服务。请勿提交密钥。

## S 臂方法

[`scripts/run_p1_fixed_sql.py`](../scripts/run_p1_fixed_sql.py) 仅读取可见 SQLite、`data/p1/cohort.json`、四份协议和 `data/synonyms.json`。它按协议中明确的编码、时间窗、阈值执行只读 SQL，输出逐条状态、证据行和三态决定。运行时**不读取**完整库、`ground_truth.json` 或删减清单。评估完成后才由 `src/eval/harness.py` 对照独立真值。

```text
python scripts/run_p1_fixed_sql.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --protocols-dir protocols --out results/p1_S.jsonl
python -m src.eval.harness --truth data/p1/ground_truth.json --outputs results/p1_S.jsonl --results results/results_p1_S.csv
```

只运行测试集时加 `--split test --out results/p1_S_test.jsonl`，并将 `data/p1/ground_truth.json` 按 `data/p1/cohort.json` 的 `test` 患者 ID 临时过滤成测试集真值后再运行 harness。该临时真值只供评估器使用。脚本拒绝覆盖已有输出；重跑时需使用新路径或先备份旧文件。

## 已得到的结果

| 协议 | 合格 | 排除 | 待复核 |
|---|---:|---:|---:|
| `PROTO-TRIAL-HEALTHY-001` | 65 | 33 | 28 |
| `PROTO-TRIAL-OBESITY-001` | 28 | 70 | 28 |
| `PROTO-TRIAL-HTN-001` | 4 | 106 | 16 |
| `PROTO-MEDICARE-IBT-001` | 13 | 89 | 24 |
| **合计** | **110** | **298** | **96** |

全队列评估器输出：`n=504`、`n_missing=96`、`n_eligible=129`、无依据裁决率 `0/96=0`、错排除率 `0/129=0`、复核率 `96/504=19.05%`。S 臂输出与真值的逐条状态比对为 **0 处不一致**。

**独立测试集**：`n=424`、`n_missing=84`、`n_eligible=109`、无依据裁决率 `0/84=0`、错排除率 `0/109=0`、复核率 `84/424=19.81%`。测试集输出 95 条合格、245 条排除、84 条待复核。这些数字只反映固定规则基线在本组合成数据上的运行，不是模型 Agent 的正式成绩。

## 后续实验门槛

1. 在本机 `.env` 配置经团队授权的模型 API 地址、模型名与密钥；先对每份 P1 协议少量样本验证计划生成和 SQL 执行，再跑完整 D/C 两臂。记录实际模型、调用时间、token 用量和错误/重试情况。
2. 覆盖门目前仅在未穷尽时尝试补查；补查后仍未穷尽时，`src/agent/loop.py` 仍可能输出确定结论。正式比较前需补齐最终拦截，并用“漏查编码或表”的案例验证 D/C 真正产生差异。
3. D/C 的 504 条输出须各自通过 `src/eval/harness.py`，结果按相同分母报告。医保申报级 126 笔是独立补充评测，不并入这 504 条。
