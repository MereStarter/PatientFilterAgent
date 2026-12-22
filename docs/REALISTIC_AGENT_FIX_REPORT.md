# 真实风格条款 v2：Agent 修复报告（回应 `REALISTIC_AGENT_IMPROVEMENT_BRIEF.md`）

代码基线：`70567a3` + 数据侧交接提交 `7a0c776`（`protocols_realistic/`、`data/p1_realistic/`、
`results/realistic_main_70567a3/`）。本报告只记录 Agent 侧修改；`-R1` 协议、`data/p1_realistic/test_truth.json`
保持冻结未改。模型验证使用本机可用的 `deepseek-flash`（实验正式模型 `qwen3.8-flash` 需实验侧重跑；
计划缓存会在模型名不一致时自动重建）。

## 1. P0：逻辑树 + 确定性组合

- `state.Intent` 增加 `logic`；`loop.CriterionPlan` 增加 `logic` + `leaves: [LeafPlan]`。
  `decompose` 提示要求每条条款输出 AND/OR 逻辑树（单叶也输出叶节点），叶节点含 category/table/
  search_terms/code_system/predicate/time_window/units；支持新的原子谓词：
  `age / value_numeric / value_numeric_any / last_two_mean / latest_vs_previous / value /
  encounter_class / condition_any / condition_active / medication_washout / medication_stable`。
- 对真实风格中文条款（含“筛选”的文本）增加**确定性文本解析器** `rule_logic_from_text`：
  年龄区间→AND 两叶、比较词（至少/达到/达到或超过/低于/不高于/超过/为 A 至 B）→数值叶、
  “且/两项均须”/“或者/满足其一” → AND/OR、BMI OR 分支（BMI≥30 OR (27≤BMI<30 AND 高血压诊断)）、
  洗脱/稳定用药、活动/既往诊断、急诊/住院、主要保险等；解析成功时以规则树为准，LLM `logic` 兜底。
  规则仅解析条款文本，不读取真值或测试标签；错表情况下由谓词强制回正确表（`_norm_leaf`）。
- 逻辑树按叶节点独立检索/抽取/覆盖/确定性裁决（`src/agent/logic_eval.py`），用保守三值逻辑组合：
  - AND：任一 insufficient→insufficient；否则任一 not_met/expired→not_met；否则 met。
  - OR：任一 met→met；否则任一 insufficient→insufficient；否则 not_met。
  - 未支持谓词 → `insufficient` 且 reason 显式写「不支持的子条件: field=…」。
- 输出每个 criterion 增加 `logic`（AND/OR 树；叶节点含 `status/reason/evidence/coverage/time_window`），
  顶层 `evidence` 为叶节点证据展平去重；顶层 `coverage.search_scope.leaves` 列出每叶检索/截断/补查。

## 2. P0：处方起止、洗脱与未落地概念的否定

- 叙事文书解析（四种 persona 的 brief/narrative/problem_oriented/abbreviated 写法均支持）抽取：
  - 诊断：onset（首个日期）+ stop（`Resolution recorded/...`，否则 None）；
  - 用药：start + stop（`Stop date/...`，`No stop date documented` → None）；
  - 观察：日期、数值、单位（`Systolic Blood Pressure: 140.0 mm[Hg]` / `was recorded as` /
    `Result | date | label | value` 等）；主要保险文本值；急诊/住院的日期与 encounter_class。
- 叶子裁决边界（见 `tests/test_realistic_logic.py`）：
  - `medication_washout(weeks=8)`：cutoff=2026-10-20；stop 为空或 stop>cutoff → met；stop==cutoff（恰满 8 周）
    或更早 → expired；完全无处方 → not_met。
  - `medication_stable(min_weeks=4)`：start≤2026-11-17 且（stop 为空或 stop≥筛选日）→ met；否则 not_met。
  - 减重药 phentermine/orlistat 无 RxNorm 编码时：用 search_terms 药名做**全文逐行穷尽检索**
    （记录在 `coverage.search_scope.search_terms`）；无命中→`not_met` 且 `exhaustive=true`，
    不再误判 `insufficient`；若既无编码也无检索词 → `exhaustive=false` + gap note「未落地任何检索概念」，
    D 臂转待复核（不把「没搜到」与「没法搜」混同）。
- 相对时间窗由程序按 `as_of=2026-12-15` 精确换算并覆盖 LLM（12m=2025-12-15、6m=2026-06-15、
  90d=2026-09-16、8w=2026-10-20、12w=2026-09-22、4w=2026-11-17），避免日期算术 off-by-one。

## 3. P1：诊断活动状态、历史/家族史区分、最近两次不同日期

- `condition_active`：onset≤as_of 且（stop 为空或 stop≥as_of）；`condition_any`：任何 onset≤as_of 记录（忽略结束）；
  家族史/待排文本不会被解析为诊断行（需要诊断线索且描述匹配）。
- `last_two_mean / latest_vs_previous` 取**不同日期**的最近两次测量（同日多条取排序靠后者）。
- `encounter_class`：候选行按 `class:` / `setting:` / `{klass} encounter|visit` 识别并应用时间窗；
  仅病史转述（无可核对日期）不计入；日期与 encounter_class 写入证据。
- 文本检索优先按概念术语描述整词/编码匹配（避免 `blood/body/pressure` 等通用词误伤），并按类别做
  记录线索过滤（诊断/处方/观察/就诊）。

## 4. P1：覆盖门与严格配对 C/D

- 覆盖账本按叶节点记录：`documents_total/searched`、`lines_scanned`、`window`、`matched_lines`、
  `candidate_lines`、`truncated`、`supplements`、`search_terms`、`scope_note`
  （「覆盖穷尽仅指对已提供文书的检索；不代表患者病历本身完整」）。
- D 臂：对 `truncated` 叶节点补查（确定性重解析全部命中行，必要时把候选展开到全部命中行交 LLM），
  补查后记录 `supplements`；`trace.supplement_diff` 逐叶保存补查前后（状态/理由/证据 row_ref/候选数/穷尽标志）。
  若仍非穷尽且为负向结论 → 转待复核（`insufficient`，gap_note 记录）。
- C 臂：不补查，如实保留 `exhaustive=false`；harness 以诊断指标
  `nonexhaustive_negative_cases/criteria/rate` 统计（不中断评估）。
- 新增 `run_text_paired()` 与 `scripts/run_text_scd_paired.py`：同一患者/协议共享首次检索/解析/抽取结果，
  仅 D 执行补查；保存 C.jsonl / D.jsonl / paired_diff.json / summary.json。
- 压力/边界验收（`tests/test_realistic_logic.py`，14 个测试）：
  年龄 24/25/75/76；BMI 26.9/27/29.9/30 × 高血压有/无 × 无 BMI（insufficient）；
  洗脱 stop 空/边界前/当天/后一天；稳定用药 start 边界与 stop 覆盖；
  诊断 active/any 边界；缺失检索概念 vs 药名可检索；错表纠正；截断配对补查。

## 5. 结果（本地 `deepseek-flash` 验证）

### 5.1 dev 20 患者 × 7 协议 = 140 例（`results/realistic_paired_dev/`）

| 臂 | 裁决符合真值 | 条款符合真值 | unsupported | false exclusion | review | coverage 违规(例/条) | 补查叶节点 |
|---|---:|---:|---:|---:|---:|---:|---:|
| C（无门） | **140/140** | **560/560** | 0/47 | 0/30 | 47/140 (33.57%) | 3 / 4 | 0 |
| D（有门） | **140/140** | **560/560** | 0/47 | 0/30 | 47/140 (33.57%) | **0 / 0** | **12** |

- 配对共享首次结果：`paired_diff.json` 7 个病例出现补查差异（均只改覆盖/证据，不改裁决/条款状态）。

### 5.2 冻结 106 例测试集（`data/p1_realistic/test_truth.json`，742 例）

使用队友的 `results/build_p1_narrative_full.py --split test` 在本地复现测试文本书写（5,996 份文书，
未入库；与实验设置同构），运行 `scripts/run_text_scd_paired.py`（`deepseek-flash`）。
产物摘要：`results/realistic_fixed_test_deepseek/{summary.json,results_paired.csv,paired_diff.json}`。

| 臂 | 裁决符合真值 | 条款符合真值 | unsupported | false exclusion | review | coverage 违规(例/条) | 补查叶节点 |
|---|---:|---:|---:|---:|---:|---:|---:|
| C（无门） | **742/742** | **2968/2968** | 0/337 | 0/142 | 337/742 (45.42%) | 6 / 7 | 0 |
| D（有门） | **742/742** | **2968/2968** | 0/337 | 0/142 | 337/742 (45.42%) | **0 / 0** | **60** |

- 对比交接基线（C 337/424、D 334/424；hard C/D 251/318；两集条款 2609-2612/2968）：
  本版两集合 742/742 裁决、2968/2968 条款；无依据裁决 0、错排除 0、复核率与真值缺失率一致
  （所有缺失条款均正确 pending，所有充分病例均无过度待复核）。
- 配对共享首次结果：`paired_diff.json` 52 个病例发生补查差异；`decision_changed=0`、
  `criterion_status_changed=0`（自然样本截断不改变结论，D 仅消除覆盖违规）。
- 逐患者 LLM 抽取调用 = 0（确定性规则解析覆盖全部条款）；仅协议拆条计划调用模型。

## 6. P2：CAB 查询能力（独立 dev 题优化，冻结 60 题复测）

- 新增 `scripts/build_cab_dev.py` + `data/cab_dev_testset.json`：从 CAB 固定源文件（pinned revision）
  选 30 道与冻结 60 题完全无重叠的 EHRSQL 单值查询 + 10 道 EHR-Halt MIMIC-IV 拒答题（同验证规则）。
- `scripts/run_cab_p2.py` 改进：增强 MIMIC-IV schema/连接/字典标签大小写/相对时间 `current_time`/
  成本两类语义/排名题单列返回/单值返回/Don't refuse 指南；JSON/SQL 错误重试（最多 3 次，带错误反馈），
  query max_tokens 2200→3000。
- 结果（`deepseek-flash`，本机模型）：
  - **dev 40 题**：query **30/30**、refusal **10/10**（`results/cab_fix_deepseek/dev_summary.json`）。
  - **冻结 test 60 题**：query **18/20**、calculation **20/20**、refusal **18/20**，合计 **56/60**
    （`results/cab_fix_deepseek/test_summary.json`；基线 qwen3.8-flash 查询 6/20）。
    剩余失败：Q-0363（应查 transfers.careunit 而非 icustays.first_careunit）、Q-0850
    （spec_type_desc 需 `blood (ebv)` 整体匹配而非拆分）、两条 halt 拒答被模型过度回答（R-0049/R-0492）。
    这些属模型/题面语义残差；CAB 正式分数仍需实验侧用 `qwen3.8-flash` 重跑同一 `scripts/run_cab_p2.py`。

## 7. 产物清单

- 代码：`src/agent/{decompose,state,loop,logic_eval,notes}.py`；`scripts/{run_text_scd_dev,run_text_scd_paired,run_cab_p2,build_cab_dev}.py`。
- 测试：`tests/test_realistic_logic.py`（14）+ 原有测试；全量 146 tests。
- 计划缓存：`results/text_only_plans/notes/*-R1.json`（含 `logic` 与 `leaves`）。
- dev 配对结果：`results/realistic_paired_dev/`（C/D.jsonl、paired_diff.json、summary.json、results_paired.csv）。
- 冻结 test 摘要：`results/realistic_fixed_test_deepseek/`（summary/results_paired/paired_diff；大体积 C/D.jsonl 未入库，可用脚本重生成）。
- CAB：`data/cab_dev_testset.json`、`results/cab_fix_deepseek/`。
- 数据只读边界：Agent 侧仅读文书 `.txt` 与术语表（`terminology_only.sqlite`），未读取患者 SQLite/真值；
  测试文本由公开 `build_p1_narrative_full.py` 从可见库生成，仅本地验证未入库。

## 8. 未做/需实验侧完成

- 用 `qwen3.8-flash` 重跑冻结 106 test 的 S/C/D 与 CAB 60 题（本机无该模型权限；所有输出里的 `model`
  字段会写明模型；S 臂由数据侧 `results/run_realistic_fixed.py` 产生，本侧未改）。
- 规则解析器目前覆盖本批真实风格条款的常见中文模式；非“筛选”句式/全新复合语义回退到 LLM logic，
  仍建议保留 LLM 解析作为泛化路径。
