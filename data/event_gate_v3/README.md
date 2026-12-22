# 自由文书覆盖门实验数据包

本目录发布 Synthea 合成病历的英文文书与转抄、冲突测试变体。患者和事件均为合成数据。原始病历数据库、CAB 数据、密钥和运行日志不属于交付内容。[实验报告](../../results/event_gate_v3/REPORT.md)解释各组设计、指标和泛化限制。

## 从新克隆的仓库运行

在仓库根目录使用 Python 3.12 标准库。任选一条命令执行。运行会在 `results/tmp/replay-*` 下创建独立目录，保留发布结果。Windows 如有路径长度限制，可将仓库克隆到较短路径。

```powershell
# 解包跨文书组的 7,308 份 TXT
python scripts/replay_event_gate.py split --unpack-only

# 核验七组压缩包、逐条评分及配对指标
python scripts/replay_event_gate.py all --verify-only

# 在开发集上运行四臂，与存档逐例、逐条款对照
python scripts/replay_event_gate.py dev

# 复跑五组正式测试，或用 all 包括开发集
python scripts/replay_event_gate.py clean v1 light heavy split --workers 4
```

推理仅加载所选组的 TXT、冻结的协议计划和术语表。金标准、来源映射及历史输出在评分和审计时读取。仓库内已提供四臂输出，直接查看[汇总](../../results/event_gate_v3/summary.csv)或[逐项变化](../../results/event_gate_v3/split/changes.csv)无需解压。

## 文件与划分

| 参数 | 人数 | 文书数 | 文书条件 |
|---|---:|---:|---|
| dev_clean | 20 | 1,296 | 开发原文 |
| dev | 20 | 1,296 | 开发冲突 |
| clean | 106 | 5,996 | 测试原文 |
| v1 | 106 | 5,996 | 用药否认、诊断撤回或同次采集异值 |
| light | 106 | 6,314 | 每人额外 3 份摘录 |
| heavy | 106 | 7,268 | 每人额外 12 份摘录 |
| split | 106 | 7,308 | 重度转抄，另拆出 40 份外部报告 |

- [manifest.json](manifest.json) 登记文书数、真值路径和压缩包、原始输出的 SHA-256。原文与冲突版共享患者，同一划分的变体不能当作独立样本。
- [notes.jsonl.xz](notes.jsonl.xz) 是 UTF-8 JSONL 的无损 XZ 压缩包。每行含 `sets`、`path`、`sha256`、`text`。按路径和内容哈希去重后有 8,779 项。按指定集合解包后生成 `charts/<组别>/notes` 与 `registration`，临床证据的行号保持不变。
- [terminology.json](terminology.json) 提供 998 条术语，列依次为 code、description、code_system，运行时生成只含术语的 SQLite。协议计划使用已有 [qwen3.8-flash 缓存](../../results/optimized_ef0c9b7_qwen/plans)，无需模型接口。
- 原始合成文书采用 [P1 生成规则](../../results/P1_NARRATIVE_FULL_README.md)。另见[冲突构造脚本](../../scripts/build_p1_conflict_corpus.py)、[压力变体脚本](../../scripts/run_chart_stress.py)与[跨文书来源记录](../../results/chart_stress_v2/split/provenance.json)。这些生成和历史审计脚本使用实验工作站的同级目录，新克隆仓库直接使用上方的复跑入口。
- [本轮输出](../../results/event_gate_v3) 各子目录都有完整的 `outputs.jsonl.xz`、配对 CSV、变化明细和指标。原始运行摘要记录的是生成机器的文件字节哈希，检出时文本行尾可能改变。复跑入口按发布包的精确字节校验文书和归档，并比对四臂的全部裁决、条款状态与指标。
