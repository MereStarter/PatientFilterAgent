# Text-only 模式（自然语言条款 + 自由文本文书），2026-12-21

> 当前主 CLI 的文书模式默认开启事件关联和去重。D（含 T 别名）输出 D++ 并补查，C 输出 C++ 且不补查。下文记录早期版本，重现原版 C/D 请加 `--legacy`。详见[主 CLI 用法](../README.md#自由文书主-cli)。

起因：此前协议都带 `predicate` / `time_window` 结构化字段，条款文本也直接写着 LOINC/SNOMED 编码，
「拆条 + 术语落地」与「自由文本证据」并没有被真正测试。队友交付自由文本病历
（`data/p1_clinical_text_dev/`，20 位 dev 患者、86 份临床记录 + 51 条登记记录）后，本侧新增两条
text-only 路径，并把这一方向作为后续重点。

## 新增内容

### 1. text-only 协议变体 `protocols_text/`（4 份）

由 `scripts/make_text_only_protocols.py` 从 `protocols/PROTO-TRIAL-{HEALTHY,OBESITY,HTN}-001.json`、
`PROTO-MEDICARE-IBT-001.json` 生成，**`protocol_id` 不变**，但每条条款：
- 删除 `predicate` / `time_window` 结构化字段；
- 改写为自然中文句子，不出现任何 LOINC/SNOMED/RxNorm 编码；
- 单位用自然写法（`mmHg`、`kg/m2`，DB 里是 `mm[Hg]` / `kg/m2`）。

例如 `PROTO-TRIAL-OBESITY-001.json`：
- `截至 2026-12-15 年龄至少 18 岁`
- `2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不低于 30 kg/m2`
- `2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 160 mmHg`
- `截至 2026-12-15 年龄超过 70 岁`

协议顶层带 `as_of: "2026-12-15"`（供相对日期换算；degenerate 实验里文本仍写具体日期）。

### 2. Agent：条款解析与术语落地（`decompose.py` / `units.py` / `loop.py`）

- `decompose` 输出新增 **`predicate`**（`age / value_numeric / last_two_mean / latest_vs_previous /
  value / encounter_class` + `op` + `value` + `unit`）；`value_filter` 缺失时用其兜底推导；
  `predicate` 校验不合法则置空（不猜）。
- 单位规范化 `src/agent/units.py`：`mmHg → mm[Hg]`、`kg/m² → kg/m2`、`岁 → year` 等，
  用于 decompose 输出、`deterministic.py` 的比较与 `validate_generated_sql`。
- `loop.build_semantic_plan()`：只做 ① 拆条 + ② 概念落地（不生成 SQL），供文本文书模式复用；
  `build_plan()` 中若协议没给 `predicate` / `time_window`，用拆条结果补齐 `Criterion`
  （仅 demographic / observation / temporal 类别；condition / medication 仍走存在性 / 到期逻辑）。
- 术语落地不依赖文本里的编码：`收缩压→8480-6`、`BMI→39156-5(+59576-9)`、
  `原发性高血压→59621000`、`lisinopril→5 个 RxNorm 编码`、`主要保险→76437-3`。
- SQL prompt / 校验补充：`aggregate=latest` 时不得在 WHERE 写死文本取值（如 `value = 'Medicare'`），
  比较留给确定性裁决器。

### 3. 自由文本病历模式（`src/agent/notes.py`，arm `T`）

输入只读 `data/p1_clinical_text_dev/{notes,registration}/<patient_id>/*.txt`
（**不读** manifest.json / provenance.json / SQLite / 真值）。流程：

1. **拆条 / 落地**：`build_semantic_plan()`（同 text-only 协议）；
2. **检索**：确定性读取该患者全部文书（按行编号给 LLM），覆盖账本 `exhaustive=true`
   （= 文本可见病历已全部读完），`tables_queried=["notes","registration"]`；
3. **证据抽取**（LLM，1 次/患者，输出上限 8000 tokens）：对每条条款返回候选证据
   `file / quote / date / record_type / value / value_numeric / units`；
4. **证据校验（确定性，防幻觉）**：
   - `quote` 须按空白归一化后**逐字**命中 cited 文件（不命中 → 丢弃；路径写错时在全部文书里找回，仍须原文命中）；
   - 日期须等于文书日期或出现在文件中；否则从 quote 内日期推断；未来日期（> as_of）丢弃；
     形如 `Earlier chart excerpt (2022-10-30): ...` 的测量按括号日期计，**窗外值会被时间窗过滤**；
   - 数值/文本值必须出现在 quote 里；非年龄条款 quote 须含概念关键词（由术语描述/搜索词生成，
     如 `SBP`、`BMI`、`insurance`、`hypertens`）；
   - 重复引用去重；
5. **判定**：
   - 年龄：按文书 `NN y/o` / `NN-year-old` + 文书日期推算出生日期可行区间 → `as_of` 年龄区间；
     两端都满足→`met`，都不满足→`not_met`，跨阈值→`insufficient`（不猜）；
   - 数值 / 文本值 / 诊断存在性：复用 `deterministic_adjudicate`（与 SQL 模式同一实现）；
   - 用药：窗内证据→`met`；只有窗前→`expired`；穷尽无记录→`not_met`；
   - 三态与患者级决策与 SQL 模式一致；`coverage.exhaustive=true`。
6. **输出**：与 CONTRACT §4 同构；`row_ref = "<file>:L<line>"`，`extra` 保留
   `file / line / quote / date / note_date / value / value_numeric / units / record_type`。

CLI：

```text
python -m src.agent.run --protocol protocols_text/PROTO-TRIAL-OBESITY-001.json \
  --notes-dir data/p1_clinical_text_dev --db data/p1/ehr.sqlite \
  --patient <pid> --out results/one_text.jsonl
```

### 4. 文本可见 dev 真值（评估侧辅助，`scripts/build_p1_text_dev_truth.py`）

文本文书只摘录了 SQLite 可见库的一部分（如每次就诊最多列 3 条 charted conditions），
结构化 P1 真值不能直接当文本真值。脚本用 `provenance.json` 的 `source_rows`
（被真正写进文书的 observations / conditions / medications 行）在可见库上重放 oracle 规则，
生成 `data/p1_clinical_text_dev/text_truth_dev.json`（20 dev × 4 协议 = 80 条）。

- 与结构化可见真值相比，**5/80 条**存在条款状态差异：
  - `48944f7e`、`64fce978` 的高血压诊断在文书里未写出（每次就诊只列 3 条诊断），
    `EXC-01` / `INC-02`：structured `met` → text `not_met`；
  - `20919ab9` 的窗前 lisinopril 未写进文书，`INC-03`：structured `expired` → text `not_met`。
- 其中只有 `48944f7e` 的 `PROTO-TRIAL-HEALTHY-001` 患者级 true_decision 变化
  （structured `ineligible` → 文本可见 `eligible`）。该文件同时保留
  `structured_true_decision` 与 `differences_from_structured_visible` 便于追溯。
- 文本真值的 `true_decision` 由文本可见条款状态推出；`evidence_sufficient = 无 insufficient`；
  12/80 条 insufficient（4 位被删 SBP 的 dev 患者 × 5 个 SBP 条款），与结构化缺失一致。

**局限**：这是开发集评估辅助真值（由 provenance 机械推导），不是独立人工标注；
`text_truth_dev.json` 仅覆盖 development 20 人，正式文本实验仍需封存测试患者与独立标注。

## Dev 结果（20 人 × 4 text-only 协议 = 80 例）

运行：`python scripts/run_text_only_dev.py --workers 4`（本机 `deepseek-flash` 临时验证；
实验模型仍为 `qwen3.8-flash`，本机无法访问）。产物：
`results/text_only_dev_{sql,notes}.jsonl`、`results/text_only_plans/{sql,notes}/`、
`results/results_text_only_dev_{sql,notes}.csv`、`results/summary_text_only_dev.json`。

| 模式 | 对照真值 | n | 决策一致 | 条款一致 | unsupported | false exclusion | review |
|---|---|---:|---:|---:|---:|---:|---:|
| `T-SQL`（text-only 协议 + SQLite） | 结构化 dev 真值 | 80 | **80/80** | **380/380** | 0/12 | 0/21 | 12/80 (15.0%) |
| `T-NOTES`（text-only 协议 + 自由文本） | 文本可见 dev 真值 | 80 | **80/80** | **380/380** | 0/12 | 0/21 | 12/80 (15.0%) |
| `T-NOTES` 对照结构化真值 | 结构化 dev 真值 | 80 | 79/80 | 375/380 | — | — | — |

- `T-NOTES` 对结构化真值的 5 处条款差异全部来自上面 5 条「文书未写出」的记录；
  1 处决策差异即 `48944f7e` HEALTHY。
- 成本：`T-SQL` 计划 38 次调用（4 协议）、逐患者 0 次 LLM 调用；
  `T-NOTES` 计划 19 次 + 逐患者抽取 81 次（80 例，1 例因输出/网络重试多 1 次），
  prompt 203,328 / completion 186,142 tokens。
- 覆盖门回退：两条路径均 0 轮（文本模式覆盖账本恒为 exhaustive=true）。

## 截图式示例（`T-NOTES`，0d49acc5 / OBESITY-001）

- INC-01 met：文书 `2024-06-10 ... 46 y/o` → 2026-12-15 年龄区间 48–49，≥18；
- INC-02 met：BMI 记录 30.3（2026-06-15）→ ≥30；
- EXC-01 insufficient：4 份文书均无窗内收缩压（原 P1 删除了近期收缩压，文本未泄露；
  更早记录也不在窗内）→ `pending_review`（正确）；
- 与结构化真值 `eligible + evidence_sufficient=false → pending_review` 一致。

## 未做 / 下一步

- 文本任务仍只有 dev 20 人（无 text 测试集/独立标注）；需数据侧封存独立文本测试集。
- 只在 `deepseek-flash` 上做了开发验证，正式结果需实验侧在 `qwen3.8-flash` 重跑
  （`scripts/run_text_only_dev.py` 直接可用）。
- `protocols_text/` 仅覆盖 4 份 P1 协议；P1-hard（最近两次均值等）的 text-only 变体可后续补。
- 文本抽取 prompt 只迭代了一轮（修了输出截断与 quote 校验健壮性）；更稳的做法可拆成
  「先抽事实表 → 确定性裁决 → 再 LLM 复核」两段式或加入自检规则。
- 文书里 `Conditions ... include ...` 的列表是否穷尽存在语义模糊（数据侧只列了至多 3 条诊断）；
  本模式按「病历中未记录 = not_met」处理，正式实验前需与数据侧确认该约定。

---

# v2 完整文本基线 `data/p1_text_dev_complete`（2026-12-22）

队友新增的完整转写语料：20 dev 患者、**1,027 份就诊文书 + 269 份挂号文书**（逐条写出可见库里
939 诊断 / 795 药物 / 3,687 操作 / 18,369 观察 / 260 免疫接种），并写入 DOB 与就诊年龄；
最大一例 `998b314f` 有 **272 份文书、约 1.65 MB 纯文本**（原先 notes 模式整份拼入一次
prompt 的做法不可行，且 README 也提示需检查请求长度与覆盖口径）。

## 针对该数据形式的改动（`src/agent/notes.py`）

1. **确定性逐行检索候选，不再整份病历进 prompt**：`retrieve_candidates()`
   - 扫描患者**全部文书/全部行**，按概念编码（如 `8480-6`）或收紧后的概念关键词
     （去掉 blood/body/pressure/primary 等通用词；不再从术语描述取词，避免复方药名污染）
     匹配；按类别优先保留对应记录类型前缀（`Diagnosis entry` / `Medication order` /
     `Observation entry` / `Procedure entry`），排除药物行 `reason ...` 对诊断的误命中；
   - 丢弃行日期 > as_of 的行；「最新」类条款只保留时间窗内、按日期从新到旧最多 **8** 条；
     诊断/操作存在性最多 15 条、其他最多 30 条；
   - 覆盖账本 `exhaustive=true` 现在有真实依据：全文逐行扫描（trace 记
     `documents_count` / `retrieval.lines_scanned` / `candidate_lines`）。
2. **结构化转写行的确定性解析快路径**：`parse_structured_candidates()`
   - 识别 `Observation entry ... = 140.0 mm[Hg]; type numeric; parsed numeric 140.0`
     与 `... = Medicare; type text`、`Diagnosis entry ... onset DATE`、
     `Medication order ... started DATE` 等行，直接生成 Evidence（无需 LLM）；
   - 不可识别的候选行（如旧版摘要式文书）才交 LLM 抽取；LLM 漏抽时对剩余条款再聚焦重试一次，
     仍由逐字 quote/日期/数值校验兜底。
3. **年龄用 DOB 精确计算**：优先解析文书中 `Date of birth: YYYY-MM-DD`（精确到日），
   无 DOB 时回退旧的 `NN y/o` 可行区间逻辑。
4. 旧摘要式语料 `data/p1_clinical_text_dev` 保持兼容（旧格式无结构化前缀 → LLM 路径）。

## 结果（`data/p1_text_dev_complete`，20 人 × 4 text-only 协议 = 80 例）

产物带 `_complete` 后缀：`results/text_only_dev_complete_notes.jsonl`、
`results/results_text_only_dev_complete_notes.csv`、`results/summary_text_only_dev_complete.json`；
`results/text_only_dev_complete_sql.jsonl` 为同协议 SQL 模式。

| 模式 | 对照真值 | 决策一致 | 条款一致 | unsupported | false exclusion | review |
|---|---|---:|---:|---:|---:|---:|
| `T-NOTES`（完整文本） | 完整文本 dev 真值 | **80/80** | **380/380** | 0/12 | 0/21 | 12/80 (15%) |
| `T-SQL`（同协议 + SQLite） | 结构化 dev 真值 | **80/80** | **380/380** | 0/12 | 0/21 | 12/80 (15%) |

- 完整文本可见真值（provenance 重算）与结构化 dev 真值 **0 差异**（80/80 记录），
  因为每条可见记录都写进了文书；
- `T-NOTES` 逐患者 **0 次 LLM 调用**（全部由确定性候选检索 + 结构化行解析 + 确定性裁决完成）；
  最大患者 272 份文书 / 21,646 行被逐行扫描，候选中最多 33 行、单次 prompt 约 1–5k tokens；
- 759 条证据 `quote` 逐字回查全部一致；review 12/80 恰为 4 位被删 SBP 的 dev 患者 × 5 个 SBP 条款；
- 旧语料 `data/p1_clinical_text_dev` 复测仍 80/80（76 例需 LLM 抽证据，145.5k prompt / 65.7k completion tokens）；
- 全量测试 127 个通过（新增 3 个 complete 语料用例：记录类型过滤/时间窗/上限、DOB 精确年龄、大语料候选择优）。

## 仍待确认 / 局限

- 完整文本是「合成 EHR 的完整转写」，不是自然医生文风；但在这个形式下 notes 模式已经
  不再依赖 LLM 抽证据，等价于对文本做一次确定性 ETL + 同一套确定性裁决器。
- 文本测试集与独立标注仍未提供；上述仅为 dev 20 人 × 4 协议的验证（模型 qwen 重跑仍需实验侧）。
- 「最新」类候选只保留窗内最新 8 条：对 P1 四协议（最新值/存在性）充分；若未来有
  「最近两次均值」「任意阈值」类条款需扩展候选窗口（`MAX_LATEST_CANDIDATES` / `MAX_OTHER_CANDIDATES`）。

---

# 回应队友反馈：自由文本 S/C/D 三臂 + 真实检索覆盖门 + 就诊类型修复（2026-12-22）

队友反馈的三点经核对**都成立**，已修复并验证（commit 见仓库历史）：

## 1. 自由文本 S/C/D 三臂（`src/agent/fixed_text.py` / `run.py` / `notes.py`）

之前 `--notes-dir` 一律跑 T 臂（无 C/D 区分）。现在：
- `--notes-dir` + `--arm S|C|D`（`T` 兼容映射为 `D`），同一批文书 + 同一份自然语言协议
  (`protocols_text/*.json`，新增 3 份 hard 协议 text-only 变体)；
- **S**：`fixed_text.py` 固定规则基线（无 LLM、不读 SQLite 患者表，只读 `.txt`；正则解析
  Observation/Diagnosis/Medication/Encounter 行，阈值/编码/时间窗硬编码；覆盖 4 份 P1 + 3 份 hard 协议）；
- **C**：同一 Agent 流程，无覆盖门；
- **D**：同一 Agent 流程，启用文本覆盖门。

## 2. 文本覆盖账本与覆盖门（不再固定 `exhaustive=true`）

- `Coverage` 新增 `search_scope`（与 `coverage` 同块输出）：`documents_total / documents_searched /
  lines_scanned / window / matched_lines / candidate_lines / truncated / supplements /
  scope_note`；`scope_note` 明确「覆盖穷尽仅指对已提供文书的检索，不代表患者病历本身完整」。
- `retrieve_candidates` 现在同时返回**完整命中集**与**截断候选集**、`truncated` 标记；
  初始覆盖 `exhaustive = not truncated`。
- **D 臂覆盖门**：对 `truncated` 条款执行补查（确定性地重新解析全部命中行；若仍需 LLM 则把候选展开到
  全部命中行再抽取），补查后 `exhaustive=true` 并记录 `supplements`；仍不充分则转待复核。
- **C 臂**：不做补查，`exhaustive` 如实为 `false`（记入 harness 诊断指标
  `nonexhaustive_negative_cases / criteria / rate`，不再让 harness 因 C 臂违规中断）。
- 覆盖门（`gate_ok`）规则仍按 CONTRACT：`not_met/expired/insufficient` 需要 `exhaustive=true`。

## 3. 就诊类型（`encounter_class`）文本模式修复

- 候选检索：对 `encounter_class` 条款按 `class: <value>` 匹配 Encounter 行，并应用条款时间窗
  （窗外急诊/住院不进入候选）；
- 结构化解析：`Encounter <id> began DATE; class: X` → Evidence `table="encounters"`、
  `extra.encounter_class=X`、date=began 日期；
- LLM 兜底校验也支持从 quote 提取 `class:`；
- `deterministic._encounter_class` 增加时间窗过滤（SQL 硬回归 0 变化，132 tests 通过）。

## Dev 结果（20 患者 × 7 协议 = 140 例；完整文本 `data/p1_text_dev_complete`）

协议：4 份 P1 + 3 份 P1-hard；真值 `dev_truth_140.json`（P1 四协议来自 provenance 重算文本可见真值，
hard 三协议取 `data/p1_hard/ground_truth.json` development 20 人）。运行
`python scripts/run_text_scd_dev.py --workers 4`（`deepseek-flash` 仅用于协议拆条计划，
逐患者 LLM 抽取 0 次）。

| 臂 | 决策一致 | 条款一致 | unsupported | false excl | review | truncated 条款 | 补查条款 | coverage 违规（例/条款） | coverage 穷尽率 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| S 固定规则 | 140/140 | 640/640 | 0/20 | 0/38 | 20/140 | 0 | 0 | 0 / 0 | 1.000 |
| C 无覆盖门 | 140/140 | 640/640 | 0/20 | 0/38 | 20/140 | 17 | 0 | **3 / 5** | 0.9734 |
| D 带覆盖门 | 140/140 | 640/640 | 0/20 | 0/38 | 20/140 | 17 | 17 | **0 / 0** | 1.000 |

- 17 个 truncated 条款全部来自 `998b314f`（272 份文书、窗内 35 次 SBP/BMI/保险 > 候选上限 8）；
  C 臂在 5 个负向结论上出现 `exhaustive=false`（违规），D 臂补查（`expand_candidates 8→35`，
  确定性重解析全部命中行）后全部 `exhaustive=true` 且结论不变。
- 硬随机抽检：三臂均 140/140 决策、640/640 条款（含 3 份 hard 协议「最近两次均值 / 前后差 /
  急诊·住院 encounter_class」全部正确）。

## 冻结 106 例 hard 测试集快速验证（本地生成临时完整文本，未入库）

用队友的数据侧构建器（`scripts/build_p1_text_dev_complete.py` 同逻辑，断言 20 人处临时放宽）
对可见库 106 位 test 患者生成完整文本（5,996 份文书、58,136 条观察），仅作回归验证、不入仓：
- `S / C / D` 均 **318/318 决策、1378/1378 条款**；unsupported 0/60、false exclusion 0/82、
  review 60/318 (18.87%)；
- C：`truncated` 25 条款（17 例），coverage 违规 **7 例 / 10 条款**，coverage 穷尽率 0.9819；
- D：25 个 truncated 条款全部补查，coverage 违规 **0**，穷尽率 1.000；
- 先前报告的「27 个急诊条款、8 个住院条款状态错误、6 个错纳入」在本版修复后均为 0 错误
  （`encounter_class` 条款全部与真值一致）。

正式 106 例文本测试仍由数据/评估侧用封存文本与独立真值重跑（本侧只做了本地可见库转写验证）。
