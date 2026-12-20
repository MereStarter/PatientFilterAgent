# PatientFilterAgent — 医疗资格预筛 Agent

临床研究入组预筛：给定**方案条款** + **患者可见病历库(SQLite)**，agent 逐条拆解、映射术语、检索证据、逐条裁决，并在**覆盖未穷尽时禁止说「不存在」**，最终输出三态——**入组 / 排除 / 待复核（资料不足·需补件）**，每条裁决附来源与时间。

BME1322 人工智能（2026 秋）期末项目。计划书见 [`proposal.md`](proposal.md)。

## 文档导航

| 文档 | 给谁 | 内容 |
|---|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 全员 | 系统架构、7 步闭环、三态判定、四臂消融 |
| [`docs/CONTRACT.md`](docs/CONTRACT.md) | 全员（**唯一契约**） | SQLite schema、工具签名、Protocol/AgentOutput/GroundTruth JSON、指标定义 |
| [`docs/DATA_REQUIREMENTS.md`](docs/DATA_REQUIREMENTS.md) | 数据方 | 按 P0→P1→P2 交付什么、验收标准 |
| [`docs/AGENT_PLAN.md`](docs/AGENT_PLAN.md) | Agent 方（我） | 模块、七步算法、工具实现、消融开关、里程碑 |
| [`docs/JEV_INTEGRATION.md`](docs/JEV_INTEGRATION.md) | Agent 方（我） | Jev（TypeSafe System One 决策模型）接入评估与结论 |
| [`data.md`](data.md) | 数据方 | 数据来源/版本/split/seed（课程要求） |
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

- 走阿里云百炼 (DashScope) OpenAI 兼容接口：`https://dashscope.aliyuncs.com/compatible-mode/v1`。
- key 与模型名放在 `.env`（已 `.gitignore`，见 `.env.example`）；默认 `qwen-turbo`。
- 注意：免费额度下**仅 `qwen-turbo` 已开通**，qwen3.x（如 `qwen3.8-flash`）需在百炼控制台「开通」后才能用；免费层 RPM 很低，代码里需加退避重试。
- 2026-12-20 联调时百炼 `qwen-turbo` 持续返回 `429 limit_requests`（多次等待重试仍 429）——需在控制台确认免费额度/实名认证/模型开通；M1 的 LLM 联调用 `LLM_API_KEY/LLM_BASE_URL/LLM_MODEL` 环境变量临时指向 DeepSeek-Flash 完成（不影响默认百炼配置）。

## 快速开始

```bash
# 依赖：仅用 Python 标准库，无需安装
python scripts/build_toy_db.py          # 生成 data/toy_ehr.sqlite（自测用，不依赖真实数据）
python -m unittest discover -s tests     # 运行单元测试（61 个）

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
- [ ] 真实 Qwen（百炼）重跑 + 正式实验（评估方）+ 报告

## 医保费用申报审查补充包

数据侧另提供 [Medicare G0103 PSA 筛查费用申报审查](docs/PSA_CLAIM_REVIEW.md)：126 笔合成申报、逐条协议、可见/完整证据及真值。该包以申报为单位，现有患者级 Agent 和评估器尚未接入，不能混入 P1 四协议主实验的指标。
