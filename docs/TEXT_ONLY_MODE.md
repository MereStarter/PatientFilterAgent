# Text-only 模式（自然语言条款 + 自由文本文书），2026-12-21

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
