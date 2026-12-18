# 数据说明（data.md）

> 课程要求：数据来源、许可、获取方式（不提交原始数据）。此处记录版本/split/seed，保证可复现。

## 1. 数据来源与许可

| 数据集 | 用途 | 来源 | 许可 | 获取方式 |
|---|---|---|---|---|
| Synthea | 患者级主实验（可见病历库 + 全量 oracle 库） | <https://github.com/synthetichealth/synthea> | CC0（合成数据） | `./run_synthea -p <N> -s <seed>` 本地生成，导出 CSV |
| ClinicalAgentBench (CAB) | 工具级测试（查询/计算/拒答） | <https://huggingface.co/datasets/BlueZeros/ClinicalAgentBench>（test split） | 见数据集页面 | HF 下载（国内可用 hf-mirror） |

## 2. 版本

- Synthea 版本：_待填（生成后记录）_
- CAB commit / 版本：_待填_
- schema 版本：`data/schema.sql` v0.1

## 3. 可见库 vs 全量（oracle）库

- **可见库** `data/ehr.sqlite`：agent 能查询到的病历（已做缺证据注入）。
- **全量库** `data/ehr_full.sqlite`：未删减的完整数据，仅用于生成金标准 `true_decision`，**不暴露给 agent**。

## 4. 缺证据注入（复现关键）

_待填：具体删除了哪些记录、如何制造「过期」，逐条列出。_

## 5. 协议

- `protocols/`：每个协议一个 JSON，schema 见 `docs/CONTRACT.md §5`。

## 6. split 与 seed

- Synthea 生成 seed：_待填_
- 缺证据注入随机 seed：_待填_
- 训练/评测划分：本项目为固定评测集，无训练集；全部 `(patient, protocol)` 组合用于评测。

## 7. 原始数据

- 原始 CSV / SQLite **不提交**到仓库（`.gitignore` 已排除），本地路径与生成命令记录于此。
