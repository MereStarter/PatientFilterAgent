# Jev 接入可行性研究（医疗资格预筛 Agent）

> 结论先行：**暂不接入主流程；可作为「证据验证增强」+「Jev 判定对照臂」可选接入，绝不进入覆盖门。** Jev 放进覆盖门会破坏 H2 的「无 LLM 门控」主张。

## 1. Jev 是什么

TypeSafe 的 **System One 模型**：不生成文本，输入「一段状态(state) + 一组带类型的问题(questions)」，返回**带校准概率的类型化判定**。三类原语：

- **Choice**：从固定选项挑一个 → `choice` + `probabilities` + `confidence`
- **Score**：按你定义的量规打分 → `score` + 各档概率 + `confidence`
- **Noul**：真/假陈述 → 0–1 概率（无 confidence 字段）

用 RLCD（对校准决策强化学习）训练、并行采样，输出 token 免费，schema 内取值「不会类型错」。与生成式 LLM 的本质区别：LLM 逐 token 生成文本，Jev 一次性输出预定义 schema 内的值。典型用途：路由、工具门控、验证、是否完成、内容筛查。

## 2. 接入方式（Python 侧）

- **官方 SDK** `typesafe-sdk` 0.7.5：`pip install typesafe-sdk`；`TypeSafeClient().system_one(state, questions)` → `response.nouls/choices/scores`。依赖轻（anyio + httpx2 + pydantic），Python ≥3.10，同步/异步双客户端，默认重试。
- **Pydantic AI**：`pip install pydantic-ai-slim[typesafe]`；`Agent('typesafe:jev-latest', output_type=...)`。`TypeSafeModel` 是 `DecisionModel` 子类：字段→问题、联合类型→路由、不确定→交给 LLM。
- **MCP / harness hook**：社区 `jkudish/jev-mcp` 把 Jev 包成 MCP 工具；harness 钩子（模型不可见的 PreToolUse/权限钩子）走「钩子/工具/权限门」三形态。
- **开源 harness / 复刻**：`disler/ten-levels-of-jev`（IndyDevDan）、`malevrigns/agent-jev`（AgentJev，Qwen3-0.6B 候选头，自建 `/api/evaluate`）；`system-one-adapter` 让 `TypeSafeClient` 改由任意 LLM 作答（做对照用）。

> **澄清「0.6B / ~50ms」**：0.6B 指开源复刻（AgentJev、NanoJev 均 Qwen3-0.6B），不是托管 Jev。托管 Jev 是前沿模型，延迟官方称「约 100ms」（社区实测单次 103ms、往返 260–280ms）；「无 output-token 解码、输出免费」属实。

## 3. 成本 / 免费额度 / 国内可达性

- **定价**：$0.042/Mtok 输入，输出免费；单次判定社区实测约 $0.000066。
- **免费额度**：**无**。2026-09-27 起新注册不再赠 credits。
- **国内可达性**：托管端 `api.typesafe.ai` 在美国西海岸；所有网关（OpenRouter、Vercel AI Gateway、Cloudflare、Pydantic Gateway）**均在海外**。**未查到任何国内镜像或 DashScope 托管。** 我们环境（Boost Net TUN，仅国内 DashScope 稳定）直连大概率不稳。
- **自托管**：唯一「国内可达」路径是开源复刻（Laya、Kev、decider、reflex、AgentJev Qwen3-0.6B 等，多基于 Qwen 基座可本地跑），但**它们不是 Jev**（校准、confidence 语义不同，阈值不可迁移），仅作离线/私有替代。

## 4. 候选接入点（逐条对照）

| 接入点 | 适配度 | 理由 |
|---|---|---|
| 逐条裁决 met/not_met/expired/insufficient | 较合适 | 对证据表做四选一 Choice 是典型封闭集判定；但 `expired` 需日期比较、`insufficient` 依赖覆盖门先放行——**两项必须代码做**（Jev 官方「jaggedness」失败模式明确不做算术/日期） |
| 覆盖门穷尽性判定 | 不合适 | 必须确定性规则（见 §5） |
| 工具调用筛查（SQL 是否安全/允许） | 不合适 | SQL 安全是确定性语法/白名单问题，`sql_guard` 正则已够且可审计；用模型做安全门是错误工具 |
| 表路由（该查哪张表） | 可但不必要 | 封闭集分类是 Jev 强项，但 CONTRACT 已有 `category` 路由线索 + `terminology.search` 按 code_system→表确定性解析，增量价值小 |
| 证据验证（证据是否支撑该判定） | **最合适** | Jev 教科书场景，对应官方 verify-llm-outputs / citation-check cookbook |

## 5. 与 H2 覆盖门的关系（关键判断）

**明确结论：把 Jev 放进覆盖门会破坏 H2 的「无 LLM 门控」主张。**

1. 我们的门是「确定性、零 LLM」纯规则（`coverage.py`），H2 干净性正依赖「同一状态必得同一判定、可机械检查」。
2. Jev 虽不生成文本，但仍是**学习到的神经模型**（RLCD），无 seed/temperature，官方只承诺「极其一致」而非逐位可复现，社区已观测到相同请求的微小差异。用它做穷尽性检查 = 引入非确定性，且是「用模型判断自己查没查全」的循环依赖（ARCHITECTURE §9 已否决「第二个 LLM 做覆盖检查」）。
3. 因此 Jev 定位应为**门之外的廉价判定**（逐条裁决 / 证据验证），而非门的一部分。
4. 「半模型化门」对照臂的正确做法：让 Jev 替代 qwen-turbo 做**逐条裁决**，而**穷尽性硬约束仍由确定性账本执行**（insufficient/not_met ⟹ exhaustive=true 不变）。这实际是「Jev 判定臂」，不是「Jev 门」，可作为 H2 的额外对照（门 vs 大模型之外，再加「门 vs 廉价校准判定模型」）。

## 6. 结论与建议

- **用在哪**：①证据验证（Noul/Choice 判断「证据行是否支撑该条 status」），作 adjudicate 前的廉价 cross-check；②「Jev 判定臂」对照（替代 qwen-turbo 做裁决，覆盖门保持确定性）。
- **怎么接**：只加 `call_jev()` 封装（SDK + 指数退避 + base_url 可切），走 `arm_config` 开关，不侵入覆盖门与 CONTRACT。
- **风险**：①可用性——托管端海外、无国内镜像，TUN 网络下直连不稳（**未查到国内可用路径**，只能网关重试或自托管复刻）；②确定性/审计——Jev 非逐位可复现，对照臂须记录 `model` 版本 + 概率，不可用于硬约束；③中文——官方仅称 1.14「更好的多语言」，CJK 精度未验证，中文条款/病历须先小样本自测；④无免费额度——需付费 key 或网关 key。

## 来源

- Jev Wiki（社区二手，已与一手文档交叉）：`jevwiki.ai/raw/wiki/{concepts/system-one, reference/models-and-pricing, reference/python-sdk, reference/pydantic-ai, syntheses/when-not-to-use-jev, guides/jev-in-agent-harnesses, ideas/open-replicas, ideas/platforms-and-gateways}.md`
- TypeSafe 官方：`docs.typesafe.ai/introduction/coding-agents`、`docs.typesafe.ai/models`、`docs.typesafe.ai/sdk/python`
- Pydantic：`pydantic.dev/docs/ai/models/typesafe/`
- 开源：`github.com/malevrigns/agent-jev`（AgentJev，Qwen3-0.6B 复刻）、`github.com/disler/ten-levels-of-jev`

（注：`jkudish/jev-mcp`、`JevAgentHarness/JevAgentHarness` 本次未能从 GitHub 独立核实——api.github.com 经当前网络不可达；仅按任务提示列为社区 MCP/harness 方案。）
