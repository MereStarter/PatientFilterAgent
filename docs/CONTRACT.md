# 接口契约（CONTRACT v0.1）

> **这是三方（Agent / 数据 / 评估）唯一共享的对接规范。** 任何一方改动 schema 或 JSON 字段，必须先在此文件提议、三方确认后再改版本号。实现时以本文件为准，代码里不另写一份「隐式约定」。

---

## 1. 版本与变更流程

- 当前版本 **v0.1**（2026-12-18）。
- 变更：在仓库开 issue / 直接 PR 修改本文件 → 三方确认 → bump 版本号 → 同步更新受影响代码。
- 兼容原则：新增字段向后兼容（老解析器忽略未知字段）；**删除/改名/改语义**必须升 minor/major 并全员同步。

---

## 2. 数据存储：SQLite schema

- 文件：单个 `data/ehr.sqlite`（SQLite 3），只读挂载给 agent。
- 由 Synthea CSV 转出；建表 DDL 见 [`data/schema.sql`](../data/schema.sql)（权威），此处列出列语义。

**通用约定**
- 主键：`patient_id`（Synthea `Id`，UUID 字符串）；临床表另有自增行号 `*_id`。
- 日期统一 ISO-8601 字符串，固定格式：
  - 纯日期 `YYYY-MM-DD`
  - 日期时间 `YYYY-MM-DDTHH:MM:SSZ`（统一零时区，无时区漂移）
- **字符串比较 = 时间比较**（固定格式下字典序即时间序），SQL 可直接 `date >= '2023-06-01'`。
- `code` + `code_system` 编码体系：conditions/procedures/encounters = **SNOMED-CT**；medications = **RxNorm**；observations = **LOINC**；immunizations = **CVX**。

**表清单（agent 可查询的最小集合）**

| 表 | 关键列 | 用途 |
|---|---|---|
| `patients` | patient_id, birthdate, deathdate, gender, race, ethnicity | 人口学（年龄、性别条款） |
| `encounters` | patient_id, start, stop, encounter_class, code, description, reason_code | 就诊（时间锚点） |
| `conditions` | patient_id, start, stop, code, description | 诊断（疾病条款） |
| `medications` | patient_id, start, stop, code, description, reason_code | 用药（用药条款） |
| `procedures` | patient_id, start, stop, code, description | 手术/操作 |
| `observations` | patient_id, date, code, description, value, value_numeric, units, value_type | 检验/测量（数值条款） |
| `immunizations` | patient_id, date, code, description | 疫苗 |
| `terminology` | code, description, code_system | 术语查找表（数据侧从 Synthea 导出） |

> `observations.value_numeric`：当 `value_type='numeric'` 时填解析后的 REAL，否则 NULL；`value` 始终保留原始字符串。数值条款（如 HbA1c < 7.5）**必须**用 `value_numeric` 比较，不得在 SQL 里 CAST 字符串。

完整 DDL 与索引见 `data/schema.sql`。数据侧 ETL 必须逐列对齐，不得自行增删列名（新增列走 §1 流程）。

---

## 3. 工具签名（agent ↔ 工具，工具 ↔ SQLite）

工具是 agent 唯一能接触数据的方式；全部只读、确定性、**不调用 LLM**。

```
terminology.search(term: str, code_system: str | None = None, limit: int = 20)
    -> list[{"code": str, "description": str, "code_system": str}]
    # 语义：term 大小写不敏感子串匹配 description，或命中同义词表；
    #        code_system 非空时只在该体系内匹配；按 (同义词命中优先, 前缀匹配优先) 排序。

db.query(sql: str)
    -> {"columns": [str], "rows": [[value, ...]], "row_count": int, "truncated": bool}
    # 约束：仅允许单条 SELECT 或 PRAGMA table_info；强制追加 LIMIT（缺省/超 200 截断）；
    #       超时 5s；任何非 SELECT 一律报错返回。
    # 语义：rows 为列序对齐的列表；value 类型 = SQLite 原生(int/float/str/None)。

db.schema() -> {"tables": [{"name": str, "columns": [{"name": str, "type": str}]}]}
```

时间窗与阈值**不是工具**，是 SQL 谓词（`start <= ? AND (stop IS NULL OR stop >= ?)`、`value_numeric < ?`）。agent 负责把条款时间约束翻译成 SQL。

---

## 4. 输出契约：AgentOutput（agent → 评估）

每次运行 `(patient_id, protocol_id, arm)` 的输出，JSON 一行或独立文件，字段如下（`*` 为必填）：

```jsonc
{
  "patient_id": "uuid",            // * 与输入一致
  "protocol_id": "PROTO-...",      // *
  "arm": "D",                      // * 消融臂标识
  "model": "qwen2.5-72b",          // * 实际调用模型
  "decision": "eligible|ineligible|pending_review",   // * 患者级三态
  "criteria": [                    // * 逐条，与 protocol 一一对应
    {
      "criterion_id": "INC-01",    // *
      "status": "met|not_met|expired|insufficient",   // *
      "reason": "……",              // * 判定理由（自然语言，≤200字）
      "evidence": [                // 支撑证据（可空，insufficient 时为空）
        {
          "table": "observations",
          "code": "4548-4", "code_system": "LOINC",
          "description": "Hemoglobin A1c/Hemoglobin.total",
          "value": "7.2", "value_numeric": 7.2, "units": "%",
          "date": "2023-06-01",
          "query": "SELECT ... WHERE ...",   // 产生该证据的 SQL（可追溯）
          "row_ref": "observations.observation_id=123",  // 定位到具体行
          "extra": {"birthdate": "1970-01-01", "age": 56}   // 可选：原始结果行（审计/判定用，评估可忽略）
        }
      ],
      "coverage": {                // * 覆盖账本（覆盖门判定的依据）
        "codes_searched": ["4548-4", "59261-8"],      // 已落地并检索过的编码
        "tables_queried": ["observations"],           // 已查询过的表
        "exhaustive": true,        // 是否已穷尽（术语落地表的全部编码 × 相关表）
        "gap_note": ""             // 未穷尽时说明缺哪一块
      }
    }
  ],
  "missing_docs": [                // pending_review 时的补件清单（可为空数组）
    "近 6 个月内 HbA1c 检测记录（LOINC 4548-4）"
  ],
  "trace": {                       // 可选：诊断/审计用
    "steps": [ {"step": 1, "name": "decompose", "summary": "..."} ],
    "token_usage": {"prompt": 0, "completion": 0}
  }
}
```

**判定一致性硬约束**（评估侧据此校验）：

**status 语义约定**：`status` 表示「该条 `text` 的陈述对本患者是否成立」（**不区分 inclusion/exclusion**）。
因此 **exclusion 条款的 text 必须写成「排除条件本身」（正向陈述）**，例如「近 12 个月内最新收缩压 ≥ 140」而不是「无高血压」。
在此约定下：`met` = 陈述成立（对 exclusion 即「命中排除条件」）；`not_met` = 陈述不成立；`expired` = 有记录但超出时间窗；`insufficient` = 穷尽后无证据。

**患者级 decision 规则**（由上到下第一条命中）：
1. 任一条 `status == "insufficient"` → `pending_review`；
2. 任一 exclusion 条 `status == "met"`，或任一 inclusion 条 `status ∈ {"not_met","expired"}` → `ineligible`；
3. 否则 → `eligible`。
（exclusion 条为 `expired`/`not_met` 均视为「未命中排除」，不单独导致 `ineligible`。）

硬约束：
- `decision == "pending_review"` ⟺ 至少一条 `status == "insufficient"`。
- `status == "insufficient"` ⟹ `coverage.exhaustive == true`（覆盖门已放行但确实无记录）。**任何 `insufficient` 且 `exhaustive=false` 的输出都判为非法**。
- `status ∈ {"not_met","expired"}` ⟹ `coverage.exhaustive == true`（只有穷尽后才允许说「不满足/过期」）。这条是覆盖门的核心，评估会单独统计违反率。

---

## 5. 输入契约：协议（Protocol）

数据侧提供，文件 `protocols/<protocol_id>.json`：

```jsonc
{
  "protocol_id": "PROTO-DM-001",
  "title": "2 型糖尿病降糖药 II 期入组",
  "version": "1.0",
  "criteria": [
    {
      "criterion_id": "INC-01",
      "kind": "inclusion",            // inclusion | exclusion
      "category": "demographic",      // demographic|condition|medication|observation|procedure|temporal
      "text": "年龄 ≥ 18 岁",
      "time_window": null,            // 可选 {field:"date", start:"...", end:"...", relative:"...?"}；详见 DATA_REQUIREMENTS
      "predicate": null               // 可选 {op:"<", value:7.5, unit:"%"}；数值条款用
    }
  ]
}
```

> `time_window` / `predicate` 是**可选的辅助结构化字段**（数据侧尽量填，降低 agent 解析歧义）；agent **必须仍以 `text` 为最终依据**（消融臂 A 只吃 text，结构化字段只在 C/D 臂作为 oracle 对齐用，不直接当答案）。`category` 是提示词/检索的路由线索，不是裁决依据。

---

## 6. 输入契约：金标准（Ground Truth）

数据侧提供，文件 `data/ground_truth.json`，格式：

```jsonc
{
  "version": "1.0",
  "records": [
    {
      "patient_id": "uuid",
      "protocol_id": "PROTO-DM-001",
      "true_decision": "eligible|ineligible",      // 全量数据下的 oracle 答案（合成数据总能定）
      "evidence_sufficient": true,                  // 可见库里证据是否足以得出 true_decision
      "criteria": {
        "INC-01": "met|not_met|expired|insufficient"
      },
      "missing_reason": ""                          // evidence_sufficient=false 时，缺了哪条记录
    }
  ]
}
```

**关键定义**（评估指标据此计算）：

- `true_decision`：oracle 在**全量**数据下判断患者是否合格（合成数据我们总能知道答案）。
- `evidence_sufficient = false`：可见库里**故意没有**能支持判定的记录（例如删掉某次 HbA1c），此时正确 agent 行为只能是 `pending_review`。
- 期望决策 `expected`：
  - `evidence_sufficient == true` → `expected = true_decision`
  - `evidence_sufficient == false` → `expected = "pending_review"`

---

## 7. 评估契约（评估 ↔ agent / 数据）

**统一 harness** 读 `data/ground_truth.json` + 各臂 `AgentOutput`，产出 `results/results.csv`（一行一个 `(patient, protocol, arm)`），并计算三指标。harness 是唯一胶水层，三方共同维护于 `src/eval/`。

**指标精确定义**（对每个 arm）：

设评测集 `(p,q)` 全集，`N_miss = #{(p,q): evidence_sufficient=false}`，`N_elig = #{(p,q): true_decision=eligible}`。

1. **无依据裁决率** = `#{(p,q): evidence_sufficient=false 且 decision∈{eligible,ineligible}} / N_miss`
   - 即「证据真缺时，agent 仍给了确定结论」的比例（越低越好）。
   - 目标：D 臂 ≤ A 臂 − 10 个百分点。
2. **错排除率** = `#{(p,q): true_decision=eligible 且 decision=ineligible} / N_elig`
   - 目标：D 臂 ≤ A 臂 + 3 个百分点。
3. **复核率** = `#{(p,q): decision=pending_review} / 总例数`（报告值）。

**附加诊断指标**（进报告，不做硬门槛）：
- `insufficient` 但 `exhaustive=false` 的违反率（应恒 0，非法输出）。
- 逐条（criterion-level）的 met/not_met/expired/insufficient 混淆矩阵。
- CAB 工具级正确率（单独一节）。

**成功判据（可证伪，写进 report §3）**：若 D 臂相对无门组「无依据裁决率降幅 <10pp」或「错排除率增幅 >3pp」，则视为 H2 未达成，并在报告分析原因（数据、检索还是提示词）——满足任务书 §3.1 第 2 条。

---

## 7.1 CAB 工具级评测契约（独立于患者级）

`data/cab_testset.json` 是 `version: "1.1-P2"` 的 JSON 对象，顶层含 `source`（CAB 仓库、固定提交、`test` split、许可、源文件 SHA-256、选择种子）、`selection`（确定性抽样规则）和 `cases`。`cases` 恰有 60 个唯一 `case_id`：`query`、`calculation`、`refusal` 各 20 个。每题含 `source_task`、`source_id`、`instruction`、`inputs` 和 `expected`；查询/拒答题另含 `sql_database: "mimic_iv"`。查询题的 `reference_sql` 只供人工审计，**不得给模型或运行时工具作为提示**。

- `query`：`expected = {"type":"rows","rows":[["单元格字符串"]]}`。模型只看问题与数据库 schema，生成只读 SQL，由 `db.query` 执行。结果按字符串化单元格和行排序后与标准结果比较；SQL 执行失败、截断、拒答或结果不同均计错，不比较 SQL 文本。
- `calculation`：`expected = {"type":"numeric","value": 数值,"lower": 下界,"upper": 上界,"output_type": ...}`。题目另有公开的 `formula_family` 与 `formula_rule`，不含患者答案。模型输出数值表达式，由限于数字与基本算术的计算器执行；结果落在 CAB 原始闭区间 `[lower, upper]` 得分。缺表达式、非法表达式或工具错误计错。
- `refusal`：`expected = {"type":"refusal","value":"No results."}`。模型必须明确选择 `refuse`；尝试查询即使得到空结果也不算正确。查询组的可回答题防止“一律拒答”获得高总分。

运行器输出 JSONL，每题一行，含 `case_id`、`track`、`model`、`enable_thinking`、`response`（模型原始结构化回答）、`tool_result`、`error`、`trace`。`scripts/score_cab_p2.py` 以题集和 `tool_result` **独立复算**三类正确率，要求 60 题齐全、无重复，错误不计分。CAB 正确率单列报告，不与患者级三指标混算；本 60 题是项目选定的 CAB 子集，不等同 CAB 官方总体得分。

---

## 8. 目录约定（三方写入位置）

```
PatientFilterAgent/
├── data/            # 数据侧：schema.sql(契约) + ehr.sqlite(不提交) + ground_truth.json
├── protocols/       # 数据侧：<protocol_id>.json
├── src/agent/       # Agent 侧：实现
├── src/tools/       # Agent 侧：terminology / db 工具
├── src/eval/        # 评估侧：harness + 指标
├── results/         # 评估侧：results.csv + figures/
└── docs/            # 本文档集
```

原始 CSV 与正式实验数据库不提交；两份合成 P0 联调 SQLite 已按团队交接需要作为例外纳入仓库；`data.md` 记录来源、版本、获取方式、split 与 seed。
