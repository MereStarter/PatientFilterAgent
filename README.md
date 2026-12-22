# PatientFilterAgent — 医疗资格预筛 Agent

临床研究入组预筛：给定**方案条款** + **患者可见病历库(SQLite)**，agent 逐条拆解、映射术语、检索证据、逐条裁决，并在**覆盖未穷尽时禁止说「不存在」**，最终输出三态——**入组 / 排除 / 待复核（资料不足·需补件）**，每条裁决附来源与时间。

BME1322 人工智能（2026 秋）期末项目。计划书见 [`proposal.md`](proposal.md)。

## 文档导航

自由文书覆盖门实验 v3 提供[结果与局限](results/event_gate_v3/REPORT.md)、[合成文书与离线复跑说明](data/event_gate_v3/README.md)及[四臂指标](results/event_gate_v3/summary.csv)。

| 文档 | 给谁 | 内容 |
|---|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 全员 | 系统架构、7 步闭环、三态判定、四臂消融 |
| [`docs/CONTRACT.md`](docs/CONTRACT.md) | 全员（**唯一契约**） | SQLite schema、工具签名、Protocol/AgentOutput/GroundTruth JSON、指标定义 |
| [`docs/DATA_REQUIREMENTS.md`](docs/DATA_REQUIREMENTS.md) | 数据方 | 按 P0→P1→P2 交付什么、验收标准 |
| [`docs/AGENT_PLAN.md`](docs/AGENT_PLAN.md) | Agent 方（我） | 模块、七步算法、工具实现、消融开关、里程碑 |
| [`docs/JEV_INTEGRATION.md`](docs/JEV_INTEGRATION.md) | Agent 方（我） | Jev（TypeSafe System One 决策模型）接入评估与结论 |
| [`docs/AGENT_OPTIMIZATION_UPDATE.md`](docs/AGENT_OPTIMIZATION_UPDATE.md) | 全员 | 回应优化 brief：确定性数值裁决器、查询校验、回归结果 |
| [`docs/TEXT_ONLY_MODE.md`](docs/TEXT_ONLY_MODE.md) | 全员 | Text-only 模式：自然语言条款 + 自由文本病历（`protocols_text/`、`notes.py`、dev 结果） |
| [`docs/REALISM_LITERATURE_REVIEW.md`](docs/REALISM_LITERATURE_REVIEW.md) | 全员 | 真实纵向病例/文书生成文献调研与任务真实性改进建议 |
| [`docs/REALISTIC_AGENT_FIX_REPORT.md`](docs/REALISTIC_AGENT_FIX_REPORT.md) | Agent 方 | 真实风格 v2 修复：逻辑树/洗脱/活动诊断/覆盖门/配对 C-D/CAB |
| [`docs/REALISTIC_PROTOCOLS_V2.md`](docs/REALISTIC_PROTOCOLS_V2.md) | 数据/评估方 | 真实风格文本条款 v2、来源、真值与可见性边界 |
| [`docs/REALISTIC_AGENT_IMPROVEMENT_BRIEF.md`](docs/REALISTIC_AGENT_IMPROVEMENT_BRIEF.md) | Agent 方 | v2 实验错例、修复优先级和开发集验收要求 |
| [`data.md`](data.md) | 数据方 | 数据来源/版本/split/seed（课程要求） |
| [`docs/P2_CAB_DELIVERY.md`](docs/P2_CAB_DELIVERY.md) | 数据/评估方 | CAB 工具级 60 题的来源、评分、结果与复现 |
| [`docs/P1_HARD_EXPERIMENT.md`](docs/P1_HARD_EXPERIMENT.md) | 数据/评估方 | 独立 P1 困难集、S/C/D 复测与误差分析 |
| [`ai-usage.md`](ai-usage.md) | 全员 | AI 使用声明（课程要求） |

## 目录结构（映射课程要求）

```
project/                # 本仓库即课程 project/ 目录
├── README.md           # 复现说明（课程 4.2）
├── proposal.md         # 计划书（12-09）
├── report.md           # 书面报告（12-23，≤4000 字）
├── video.mp4           # 演示视频（12-27，≤3min）
├── src/                # 全部源码：agent/ tools/ eval/
├── data.md             # 数据来源/许可/获取方式（不提交原始数据）
├── results/            # results.csv + figures/
└── ai-usage.md         # AI 使用声明
```

## 三方分工

- **Agent/工具**（本侧）：`src/agent/`、`src/tools/`
- **数据/真值**：`data/`、`protocols/`、`data/ground_truth.json`
- **评估/写作**：`src/eval/`、`results/`、`report.md`

协作只通过 [`docs/CONTRACT.md`](docs/CONTRACT.md) 对接，改字段先提 issue。

## 模型与 API

- `src/agent/llm.py` 使用 OpenAI 兼容接口。将密钥、接口地址、模型名写入本机 `.env`（已忽略，不提交）；支持 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`，也支持 `BAILIAN_API_KEY` / `DASHSCOPE_BASE_URL` / `BAILIAN_MODEL`。未指定时默认百炼接口及 `qwen-turbo`。
- P1 正式患者级实验使用千问 AI 平台的 `qwen3.8-flash`、`LLM_ENABLE_THINKING=false`。测试集结果、真实调用量及覆盖门探针见 [`docs/P1_EXPERIMENT_STATUS.md`](docs/P1_EXPERIMENT_STATUS.md)。
- 早期 P0 联调用默认百炼 `qwen-turbo` 曾遇到 429 限流；这是历史记录，不代表本次 P1 的接口状态。

## 快速开始

```bash
# 依赖：仅用 Python 标准库，无需安装
python scripts/build_toy_db.py          # 生成 data/toy_ehr.sqlite（自测用，不依赖真实数据）
python -m unittest discover -s tests     # 运行单元测试

# 用 P0 数据跑 D 臂（需要 .env 里的百炼 key；或临时用环境变量覆盖 LLM_*）
python -m src.agent.run --protocol protocols/PROTO-BP-001.json --arm D \
    --truth data/ground_truth.json --out results/p0_D.jsonl
# 消融臂：--arm C（同流水线无覆盖门）/ --arm S（固定 SQL 基线，无 LLM）；E = D + --model <大模型>
# 用评估 harness 打分
python -m src.eval.harness --truth data/ground_truth.json \
    --outputs results/p0_D.jsonl --results results/results_p0_D.csv
```

## 状态

- [x] 架构 / 接口契约 / 数据需求 / agent 方案 已设计（2026-12-18）
- [x] `src/tools/` 工具层实现（terminology / db / sql_guard + toy DB + 单测）
- [x] `src/agent/` 七步闭环实现（decompose / ground / retrieve / adjudicate / coverage / loop / run）
- [x] 消融臂开关：D（带覆盖门）/ C（无盖门）/ S（固定 SQL）；E = D + `--model`
- [x] 数据侧 P0 烟测包（53 人 Synthea 导入；28 例收缩压联调真值，非正式实验）
- [x] 数据侧 P1 主实验包（126 位独立患者、4 个协议、40 位缺证据患者；见 `docs/P1_DATA_DELIVERY.md`）
- [x] M1 联调：D 臂在 P0 28 例上 28/28 正确（unsupported=0，false_exclusion=0，review=2/28）；C 臂（无门）同流水线可跑；S 臂 28/28
- [x] 真实千问患者级 P1 正式实验：S/C/D 三组测试集各 424 条；三项指标持平，覆盖门在自然样本中未触发；见 `docs/P1_EXPERIMENT_STATUS.md`
- [x] P1 困难集独立复测：3 份合成协议、S/C/D 各 318 条；平均血压条款暴露模型裁决错误，覆盖门仍未自然触发；见 `docs/P1_HARD_EXPERIMENT.md`
- [x] P2 CAB 工具级固定子集：查询、计算、拒答各 20 题。优化后千问复跑为 54/60，见 [本轮实验报告](results/optimized_ef0c9b7_qwen/REPORT.md#p2-cab)。
- [x] 真实风格条款 v2：7 份独立版本协议；自由文书 P1/困难集 S/C/D 各 742 条，CAB P2 同轮复跑 45/60；见 `results/realistic_main_70567a3/REPORT.md`
- [x] 真实风格条款 v2 优化后复跑：P1 常规集和困难集的 S/C/D 裁决均与冻结真值一致。见 [评分与覆盖门配对结果](results/optimized_ef0c9b7_qwen/REPORT.md)。
- [ ] 课程书面报告与演示

## 医保费用申报审查补充包

数据侧另提供 [Medicare G0103 PSA 筛查费用申报审查](docs/PSA_CLAIM_REVIEW.md)：126 笔合成申报、逐条协议、可见/完整证据及真值。该包以申报为单位，现有患者级 Agent 和评估器尚未接入，不能混入 P1 四协议主实验的指标。
