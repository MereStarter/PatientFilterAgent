# 数据侧需求清单（给实验/数据方）

> 目标：让你在 **agent 还没写完之前**就能独立开始搭数据。按优先级排序——**P0 先做**（agent 侧拿到就能联调），P1/P2 陆续补齐。所有产出必须对齐 [`CONTRACT.md`](CONTRACT.md) 的 schema 与 JSON 字段，改字段先提 issue。

---

## P0 —— 最小可联调包（本周先做，2~3 天）

Agent 侧只要拿到下面三样就能开始写/测工具和闭环，不需要完整 100 例。

### P0.1 一个 20 例的 Synthea 烟测库 `data/ehr.sqlite`

- 用 [Synthea](https://github.com/synthetichealth/synthea) 生成 **20 名患者**（`./run_synthea -p 20 -s <seed>`），导出 CSV。
- 转成 SQLite，**严格按 [`data/schema.sql`](../data/schema.sql)** 建表（列名、编码体系、日期格式都不许改）。
- 至少覆盖：`patients / conditions / medications / observations / encounters` 五张表（其余可后补）。
- **验收**：`db.query("SELECT * FROM observations LIMIT 5")` 能返回列名与 `schema.sql` 完全一致；`observations.value_numeric` 在数值型行非空。

> 若你还没装 Synthea/嫌慢，可先用手工构造的 3~5 例假数据（一个明确糖尿病+高 HbA1c、一个明确无、一个记录过期）把 schema 跑通，再换真实 Synthea。但最终主实验必须是 Synthea 生成。

### P0.2 一个示例协议 `protocols/PROTO-DM-001.json`

- 用 [`CONTRACT.md §5`](CONTRACT.md) 的 schema 写 **1 个协议**，建议贴合 Synthea 能生成的字段，例如「2 型糖尿病 + 近 6 个月 HbA1c < 7.5% + 年龄 ≥ 18」，含 2~3 条 inclusion、1~2 条 exclusion。
  - **exclusion 条款的 `text` 必须写成「排除条件本身」的正向陈述**（如「舒张压 ≥ 90」/「确诊 1 型糖尿病」），不要写「无高血压」这类双重否定。因为逐条 `status` 统一表示「`text` 陈述是否成立」：对 exclusion 条 `met` = 命中排除。详见 CONTRACT §4。
- 每条尽量填 `category`、`predicate`、`time_window` 结构化字段（降低解析歧义）。
- **验收**：agent 侧能按 schema 逐条 parse，且每条 `criterion_id` 全局唯一。

### P0.3 烟测金标准 `data/ground_truth.json`

- 只覆盖 P0.1 里你**人工能确认**的 `(patient, protocol)` 组合（哪怕只有 5~10 例）。
- 按 [`CONTRACT.md §6`](CONTRACT.md) 填 `true_decision / evidence_sufficient / criteria / missing_reason`。
- **至少故意做 2 例 `evidence_sufficient=false`**（删掉/不生成某条关键记录），用来测「资料不足→待复核」路径。
- **验收**：harness 能读入并算三指标；`evidence_sufficient=false` 的例子里 `expected=pending_review`。

---

## P1 —— 主实验数据（拿到 P0 联调反馈后，约 1 周）

### P1.1 正式 100+ 例患者库

- 规模：**≥100 例**（提案约定），其中**缺证据例 ≥30**（`evidence_sufficient=false` 的患者数）。
- 缺证据注入方式（选一或组合，**记录在 data.md**）：
  1. **自然缺失**：选条款不覆盖所有患者（如「近 6 个月 HbA1c」——很多 Synthea 患者根本没测）；
  2. **主动删除**：对某 `(patient, record)` 从可见库删掉某次 HbA1c/诊断，制造「有病史但记录缺失」；
  3. **过期制造**：把某条记录 `date` 改到时间窗外，制造 `expired`。
- 建议缺证据例里同时含 inclusion 缺失和 exclusion 缺失（否则错排除率的估计有偏）。
- **验收**：`N_miss ≥ 30`，`N_elig`（真值合格者）足够算错排除率（≥30 更稳）；split 与 seed 写进 `data.md`。

### P1.2 协议集（3~5 个）

- 覆盖不同条款类型：人口学（年龄/性别）、诊断、用药、检验数值（含时间窗）、时间/过期类，至少 1 个含 exclusion。
- 每个协议都要有对应金标准（P1.3）。

### P1.3 全量金标准 `data/ground_truth.json`

- 覆盖 `P1.1 × P1.2` 全部组合；`true_decision` 由**全量数据**（删除前的完整库）确定，`evidence_sufficient` 由**可见库**（删减后）确定。
- 关键：oracle 判定要用**独立脚本 + 人工抽检**，别用 agent 自己的输出倒推（否则金标准被 agent 污染）。

### P1.4 术语表 `data/terminology.csv`（从 Synthea 自动导出）

- 三列：`code, description, code_system`，从生成的 Synthea 数据里 distinct 提取（`description` 保留原文）。
- 可选加分：同义词表 `data/synonyms.csv`（`term, code, code_system`），把条款常用词（「2 型糖尿病」「type 2 diabetes」「HbA1c」「糖化血红蛋白」）手工映射到编码，agent 的术语工具命中率会更高。

---

## P2 —— CAB 工具级测试集（与患者级实验并行，约 3~4 天）

- 来源：[ClinicalAgentBench](https://huggingface.co/datasets/BlueZeros/ClinicalAgentBench)（`test` split；实测 HF gated=false，可用 hf-mirror）。
- 只取与本项目工具相关的能力子集，**三条数各≥20** 即可（不用全量）：
  1. **查询**：给自然语言问题，检验能否生成正确 SQL/术语检索（如「某患者是否患 2 型糖尿病」）。
  2. **计算**：数值/时间窗计算（如「HbA1c 是否 < 7.5」「是否在 6 个月内」）。
  3. **拒答**：依据不足时应拒答/转人工（与覆盖门直接相关）。
- 产出 `data/cab_testset.json`（题目 + 期望答案/期望拒答），格式由评估侧与你协商，**在 CONTRACT 补充 §7.1 后再定稿**。
- **验收**：每题有唯一期望判定（含「应拒答」），agent 工具层能独立跑通并打分。
- **已交付**：固定 60 题、契约 §7.1、独立运行与评分及结果见 [`P2_CAB_DELIVERY.md`](P2_CAB_DELIVERY.md)。

---

## 交付核对表（data.md 必须记录，课程硬性要求）

- [ ] 数据来源：Synthea 版本、命令与 seed；CAB 数据集版本/split。
- [ ] 许可：Synthea（CC0/开源）、CAB 的许可证。
- [ ] 获取方式：生成命令 / HF 下载方式（含 hf-mirror 说明）。
- [ ] split：可见库 vs 全量（oracle）库的划分规则。
- [ ] seed：Synthea 与任何随机 split 的种子。
- [ ] 缺证据注入的具体操作（删了哪些、怎么制造过期），保证可复现。

---

## 三边协作节奏（建议）

| 时点 | 数据侧交付 | Agent 侧响应 |
|---|---|---|
| 本周 | P0 三件套 | 拿 P0 写工具 + 闭环骨架，反馈 schema 问题 |
| 下周 | P1 主实验数据 + 术语表 | 接真实数据联调，跑 A/D 两臂 pilot |
| 下下周 | P2 CAB 测试集 | 接 CAB 工具级评测，补 report 数据 |

> 任何字段对不上，**先改 CONTRACT 再改数据/代码**，不要各自默默调 schema。
