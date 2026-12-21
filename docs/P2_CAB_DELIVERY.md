# P2 CAB 工具级评测交付

## 来源与边界

P2 从 [ClinicalAgentBench（CAB）](https://huggingface.co/datasets/BlueZeros/ClinicalAgentBench) 的 `test` 目录固定抽取 60 题，版本为数据集提交 `d6cd0d66005beb85eb620ae05aff2b6d57e44d10`。数据集页面标注 Apache-2.0。只使用 `test/ehrsql.json`、`test/medcalc.json`、`test/ehr_halt.json` 和其自带的 `mimic_iv/mimic_iv.sqlite`。源文件及 SQLite 的 SHA-256 写在 `data/cab_testset.json`，下载脚本会逐一校验。原始文件和数据库不进入 Git。

这是 **CAB test 的固定能力子集与项目适配评分**，不是 CAB 官方 18 任务总榜。它独立于 Synthea P1 患者级的 424 条测试结果，不用于计算无依据裁决率、错排除率或复核率。CAB 的 MIMIC-IV 子集数据库也不替代 Synthea 病历库。

## 题集与唯一标准

按 `SHA-256("PatientFilterAgent-P2-v1:" + 源任务名 + ":" + 原题号)` 排序选题，完整规则由 `scripts/build_cab_testset.py` 固定：

| 类别 | 数量 | 来源 | 标准及评分 |
|---|---:|---|---|
| 查询 | 20 | `ehrsql` | 选单单元格且标准 SQL 在 CAB 自带 SQLite 上运行结果与原答案一致的题。模型生成的只读 SQL 经项目 `db.query` 执行；比较结果单元格，不要求 SQL 字符串相同。 |
| 计算 | 20 | `medcalc` | BMI、平均动脉压、阴离子间隙、高血糖校正钠各 5 题。病例原文保留患者数值，并另附统一公式规则；规则不包含代入后的数值或答案。模型给数值表达式，由安全计算器执行，落在 CAB 原始上下界内得分。 |
| 拒答 | 20 | `ehr_halt` 的 MIMIC-IV 子集 | 原答案和原 SQL 均为 `null`；必须明确返回拒答。查询组的 20 条可回答题同时作为“全部拒答”的反例。 |

三类题的原始题号、题面、期望输出、查询参考 SQL（仅用于审计，**不送给模型**）见 `data/cab_testset.json`。原题分布和筛选条件固定；由于只取可由本项目工具评分的子集，不能把这里的正确率当作 CAB 全集成绩。计算题增加公式规则是项目适配：尤其校正钠存在不同常用系数，本题集采用 CAB 参考解释中的 `0.024 × (glucose mg/dL − 100)`，避免无唯一答案。

## 运行与结果

`scripts/run_cab_p2.py` 对查询与拒答题给模型相同的 CAB 数据库 schema 和自然语言问题，由模型选择生成 SQL 或拒答；SQL 走项目只读 `Database.query`。计算题由模型从病例提取数值并给出表达式，项目安全计算器只执行数字和基本算术。任何 SQL 错误、工具错误、截断或答案不符均计错。完整运行使用千问 AI 平台 `qwen3.8-flash`、`LLM_ENABLE_THINKING=false`、温度 `0`，每题 1 次模型调用，共 60 次。

| 能力 | 正确 / 总数 | 正确率 |
|---|---:|---:|
| 查询 | 7 / 20 | 35% |
| 计算 | 20 / 20 | 100% |
| 拒答 | 19 / 20 | 95% |
| **合计** | **46 / 60** | **76.67%** |

查询能力明显较弱：部分可回答题被拒答，部分生成 SQL 虽可运行但结果不符。计算高分受题型范围与显式公式提示影响；拒答题本身含“无法获取则 No results”的提示，因此拒答率也不能直接代表一般开放病历场景。结果文件 `results/cab_p2_qwen3_8_flash.jsonl` 保留每题模型响应、工具输出与错误；`results/cab_p2_summary.json` 为汇总。`scripts/score_cab_p2.py` 独立于运行器，根据题集与保存的工具结果复算，结果与汇总一致。模型服务即使温度为 0，重复运行也可能得到不同结果；此前公式未明确的试跑成绩未作为正式交付。

## 复现步骤

在仓库根目录运行（下载约 40 MB，数据库只保留本地）：

```text
python scripts/download_cab_p2.py --outdir data/cab_source
python scripts/build_cab_testset.py --source-dir data/cab_source --out data/cab_testset.json
```

本机 `.env` 配置模型接口与密钥后，运行新的输出路径：

```text
# PowerShell
$env:LLM_ENABLE_THINKING='false'
python scripts/run_cab_p2.py --testset data/cab_testset.json --db data/cab_source/mimic_iv.sqlite --out results/tmp/cab_p2_rerun.jsonl --summary results/tmp/cab_p2_rerun_summary.json --workers 4
```

只复算已交付结果，无需 API 或数据库：

```text
python scripts/score_cab_p2.py --testset data/cab_testset.json --outputs results/cab_p2_qwen3_8_flash.jsonl
```

题集格式与评分规则见 [`CONTRACT.md §7.1`](CONTRACT.md)。
