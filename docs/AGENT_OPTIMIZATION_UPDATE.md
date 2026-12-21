# Agent 优化回执（回应 `AGENT_IMPROVEMENT_BRIEF.md`，2026-12-21）

## 改了什么

### P0 确定性数值裁决器（新增 `src/agent/deterministic.py`）
模型只负责把条款解析为结构化 `predicate` / `intent`；**最终比较由程序完成**（带类型 + 单位检查）：

| predicate.field | 行为 |
|---|---|
| `age` | 按条款文本中截至日期（取最晚日期）算年龄，按 op 比较；文本含「存活」时同时检查 `deathdate` |
| `value_numeric` | 最新一条数值观察（`date, observation_id` 倒序）与阈值比较；单位必须一致，非数值不计 |
| `last_two_mean` | 窗内最近两次有效测量的算术平均与阈值比较（同日按 `observation_id` 取大者） |
| `latest_vs_previous` | 最近一次 − 前一次与阈值比较 |
| `encounter_class` | 是否有该类就诊记录（无且已穷尽 → `not_met`） |
| `value` | 最新一条文本观察与字符串比较 |

规则：
- 数值过滤：`value_numeric` 非空、单位与条款一致、编码在落地集合内、日期在时间窗内；**计算前不按阈值预过滤**；
- 只有 1 条有效测量 + `last_two_mean`/`latest_vs_previous` + 覆盖穷尽 → `not_met`；
- 无证据且覆盖穷尽 → `insufficient`；证据存在但单位/类型不符 → `insufficient`；
- `reason` 写明原始数值、日期、id 与计算过程，与 `status` / evidence 一致；
- 不可解析或证据不足时返回 `None`，回落 LLM 裁决（不猜）。

旧的 `loop._adjudicate_one` 里的临时确定性特判（单条测量、encounter_class 缺席等）已并入本模块；
condition/procedure 存在性、medication 窗口前过期（`expired`）保留在 `loop._adjudicate_one`。`rows_to_evidence`
的 `extra` 现在保留原始列（含 `None`），便于核对 `deathdate` 等字段。

### P1 结构化查询规格校验（`src/agent/retrieve.py`）
`validate_generated_sql(sql, intent, criterion)` 现在检查：
- 必须含 `patient_id = :patient_id`；
- 若有多表 `JOIN`，每个 `JOIN ... ON` 必须把 `patient_id` 等值关联（防跨患者连接）；
- 条款有起止时间窗且 `intent.table != patients` → SQL 必须包含这两个日期；
- 要求单位（`intent.units` 或 `predicate.unit`，且查 observations）→ SQL 必须含 `units` 过滤；
- `aggregate=latest`：不得在 WHERE 以 `value_numeric` 阈值过滤；必须 `ORDER BY ... LIMIT 1`；
- `last_two_mean` / `latest_vs_previous`：不得在 WHERE 按阈值过滤；必须 `ORDER BY date DESC, observation_id DESC LIMIT 2`。

`codes_in_sql` 只把**真正用于过滤的编码**（`code IN (...)` / `code = '...'`）计入覆盖账本；
SELECT 列表里的字符串等“无效文字”不再算已查（防账本虚高）。

### 测试
`python -m unittest discover -s tests` → **113 个通过**。新增：
- `tests/test_deterministic.py`：brief P0 全部验收用例（133/129→131 met；131/129→130 met；129/130→129.5 not_met；同日按 observation_id；窗外高值不顶替；不预过滤；单条→not_met；删减无记录→insufficient；单位不符/非数值→insufficient；年龄边界；存活；encounter_class；文本值）。
- `tests/test_retrieve.py`：查询规格负例（无患者过滤、跨患者 JOIN、缺时间窗、缺单位）；`codes_in_sql` 无效文字不计。
- `tests/test_regression_saved_plans.py`：保存计划通过新校验；历史 11 个均值错误修复。

## 回归结果（离线，不改写历史结果）

`python scripts/run_regression_deterministic.py` — 用 `results/p1_plans/`、`results/p1_hard_plans/` 冻结计划 + `data/p1/ehr.sqlite` 重跑 test split；结果另存：
- `results/regression_p1_D_test.jsonl`、`results/regression_p1_hard_D_test.jsonl`
- `results/summary_regression_deterministic.json`

| 回归集 | n | 条款状态不一致 | 无依据裁决率 | 错排除率 | 复核率 | LLM 调用 |
|---|---:|---:|---:|---:|---:|---:|
| P1 hard（历史 C 5 / D 6 个均值错误） | 318 | **0**（旧版 11 个错误消失） | 0/60 | 0/82 | 60/318 | **0**（全部确定性） |
| P1 | 424 | **0** | 0/84 | 0/109 | 84/424 | 106（仅「保险调查回答为 Medicare」文本条款，离线用 stub） |

说明：P1 的 106 次回落是 `PROTO-MEDICARE-IBT-001` 的 `INC-02`（无结构化 predicate 的文本等值条款）；
正式运行仍由 LLM 解析。其余全部条款在 P1/困难集上均由确定性程序裁决。

## CAB P2 查询 13 错分类（离线复核 `results/cab_p2_qwen3_8_flash.jsonl`）

按主要归因：**拒答可答题 5**（0620/0594/0407/0265/0662）、**错误表/连接 2**（0363 用 `icustays` 代替
`transfers`；0719 用 `SUM` 跨 `hadm_id` 连接）、**条件/时间窗 4**（0412/0133 用 `date('now')` 与“近一年”而非
库内 `current_time`/日历年；0850/0537 列名/时间语义错）、**聚合/排序 2**（0124 未过滤 `org_name IS NOT NULL` 取到 NULL；
0537 用 `MAX(hadm_id)` 当“最近一次住院”）、执行或结果解释 0。
这些是开放式 MIMIC-IV schema 查询错误；P1 协议文本自带明确编码与结构化 predicate，受此影响较小。
本轮未改 CAB 运行器；如需提高 CAB 查询分，下一步可做：把“最新/NULL/时间窗/日历年”等规则写进 query prompt 的
few-shot，并做生成 SQL 后的结果自检（如空值/行数合理性）。

## 未做（留给实验侧 / 下一轮）
- **覆盖门压力集**（预注册的检索遗漏压力集：漏编码、漏表、错时间窗、错聚合）——当前自然样本 D 回退仍为 0；
- **C/D 配对消融**（同一患者复用初次检索与初次裁决，再分别开关门）——当前 C/D 仍是两次独立调用；
  改进建议已写入 brief，本轮未改实验脚本；
- 正式新模型运行（本机无法访问实验用 qwen3.8-flash，模型结果需实验侧重跑新版本）。
