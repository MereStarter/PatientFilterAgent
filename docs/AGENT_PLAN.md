# Agent 侧实现方案（我负责的部分）

> 本文件是「我们这一侧」的落地方案。范围：`src/agent/` + `src/tools/`。
> 依赖 [`CONTRACT.md`](CONTRACT.md) 的接口；等数据侧 P0 三件套到位即可开工，但**工具层可以不依赖真实数据先写**（用 toy SQLite 自测）。

---

## 1. 技术选型（先定，避免返工）

| 项 | 选择 | 理由 |
|---|---|---|
| 模型 | **Qwen，走阿里云百炼 (DashScope) OpenAI 兼容接口**（`DASHSCOPE_BASE_URL`）；当前 key 免费额度仅 `qwen-turbo` 可用，qwen3.x 需控制台开通后切 `qwen3.x-flash` | 提案定 72B，免费额度只有小模型；模型名放 `.env` 可切；臂 E 换更大模型做对照 |
| Agent 框架 | **自研轻量循环**（不套 LangChain/AutoGen 等现成框架） | 课程 §8.1「不得套用现成完整项目」；且消融臂需要精确控制状态/覆盖门，自研更透明、可审计 |
| 工具协议 | 手写 function-calling：模型输出 JSON 工具调用 → 确定性执行 → 回填结果 | 简单、可控、可复现 |
| 状态 | 三张清单（裁决表/证据表/覆盖账本），每步序列化为 JSON | 覆盖门与审计的基础 |
| 语言 | Python 3.10+，依赖仅 `openai`/`requests`（或直接用 provider SDK）+ stdlib | 轻依赖、好复现 |

**为什么自研而非框架**：本项目的卖点是「清单化状态 + 无 LLM 覆盖门」，这正是框架很难精细控制、也很难讲清楚「漏条为何不可能」的地方。自研一个 ~几百行的循环，闭环完整且每一步可解释，反而更符合评分标准（问题真实 / 闭环完整 / 证据一致）。

---

## 2. 模块划分（`src/` 结构）

```
src/
├── agent/
│   ├── state.py          # 三张清单的数据结构 + 序列化
│   ├── protocol.py       # 协议 JSON 加载与校验
│   ├── llm.py            # OpenAI 兼容 LLM 封装（.env / 重试 / JSON 解析）
│   ├── decompose.py      # 步骤①：条款 → 检索意图（LLM）
│   ├── ground.py         # 步骤②：概念落地表（search_terms → 术语工具确认编码）
│   ├── retrieve.py       # 步骤③：条款 → SQL → 证据（LLM 生成 SQL → db.query）
│   ├── adjudicate.py     # 步骤⑤：逐条判定（LLM，基于证据表）
│   ├── coverage.py       # 步骤⑥：覆盖账本 + 覆盖门（**无 LLM**，纯规则）
│   ├── loop.py           # 编排 7 步闭环 + 回退控制 + ArmConfig
│   ├── fixed_sql.py      # S 臂：固定 SQL 基线（无 LLM）
│   └── run.py            # CLI 入口：--arm D|C|S、--protocol、--truth、--out
├── tools/
│   ├── terminology.py    # terminology.search（无 LLM）
│   ├── db.py             # db.query / db.schema（只读 SQLite，无 LLM）
│   └── sql_guard.py      # SELECT-only 校验、LIMIT、超时
└── eval/                 # （评估侧负责，此处在 repo 占位，三边共维护 harness）
```

---

## 3. 七步闭环的精确算法（`loop.py`）

```
run(patient_id, protocol_id, arm):
  S = State()                          # 三张清单为空
  ① S.criteria = decompose(protocol)   # 拆条
  ② S.concepts = ground(S.criteria)    # 概念落地表：criterion -> [code...]
  ③ for c in S.criteria:               # 检索（首轮）
       S.evidence[c] = retrieve(c, S.concepts[c])
  ⑤ S.adjudication = adjudicate(S)     # 基于证据表逐条判定
  ⑥ while not coverage_gate(S):        # 覆盖自检（回退循环，无 LLM）
       c = coverage.find_gap(S)        #   找出未穷尽的条款
       if 可扩展术语:  S.concepts = ground_expand(c, S)      # 回退到②补术语
       elif 可补查:    S.evidence[c] += retrieve(c, extra)   # 回退到③补查
       else:           coverage.mark_exhausted_with_gap(c)   # 记录缺哪块
       S.adjudication = adjudicate(S)  # 重判
  ⑦ return output(S)                   # 三态 + 证据 + 缺件清单
```

**回退控制**：单条款最多回退 `MAX_BACKTRACK=2` 轮，防死循环；回退轮次记入 `trace`。

---

## 4. 三张清单（`state.py`，状态即核心资产）

```python
@dataclass
class Criterion:
    id: str; kind: str; category: str; text: str

@dataclass
class Concept:            # 概念落地表一行
    criterion_id: str
    term: str;            # 条款中的自然语言概念
    codes: list[tuple[str, str]]   # [(code, code_system)]

@dataclass
class Evidence:           # 证据表一行
    criterion_id: str
    table: str; code: str; code_system: str; description: str
    value: str|None; value_numeric: float|None; units: str|None; date: str|None
    query: str; row_ref: str

@dataclass
class Adjudication:       # 裁决表一行
    criterion_id: str
    status: Literal["met","not_met","expired","insufficient"]
    reason: str

@dataclass
class Coverage:           # 覆盖账本一行
    criterion_id: str
    codes_searched: set[tuple[str,str]]
    tables_queried: set[str]
    exhaustive: bool
    gap_note: str
```

覆盖门（`coverage.py`，**纯规则、零 LLM**）：

```
gate(S) 通过 ⟺ 对每条 criterion：
   1. 已穷尽：codes_searched ⊇ ground(criterion).codes   （术语落地表的编码都查了）
              且 tables_queried ⊇ 该 category 的必查表
   2. 或已明确标注 gap（确实没有更多编码/表可查，记 gap_note）
放行规则（输出合法性的硬约束，与 CONTRACT §4 对齐）：
   - status ∈ {not_met, expired, insufficient} ⟹ exhaustive=true
   - 否则（未穷尽）→ 触发回退，禁止就此输出
```

覆盖门是**确定性函数**，同一状态必得同一判定，因此「漏条」可被机械检查出来——这正是 H2 的机制。

---

## 5. 工具层实现要点

### 5.1 `db.py`（只读 SQLite）

```python
def query(sql: str) -> dict:
    # sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    # sql_guard 校验：单条 SELECT / PRAGMA table_info；拒绝一切写/DDL/多语句
    # 自动补 LIMIT（缺省 50，上限 200，truncated 置位）
    # 5s 超时（sqlite3 set_progress_handler）
```

### 5.2 `sql_guard.py`（防御）

- 白名单：`^SELECT\b|^PRAGMA table_info`；其余报错。
- 禁止多语句（`;` 后还有内容）。
- 禁止危险函数调用（`load_extension` 等）——连接用 `mode=ro` + 不注册扩展即可兜底。

### 5.3 `terminology.py`（确定性查找）

```python
def search(term, code_system=None, limit=20):
    # 1) 同义词表精确命中（大小写不敏感）→ 最高优先
    # 2) description 大小写不敏感子串 → 其次，按前缀优先排序
    # 3) code_system 过滤
```

同义词表由数据侧提供（`data/synonyms.csv`），缺失时退化为 description 子串（可自补常见词）。

---

## 6. 消融臂的实现方式（同一份代码，开关控制）

在 `run.py` 用 `arm_config` 决定启用哪些模块，**不写多套代码**。臂分三类（对应 ARCHITECTURE §6）：

| 臂 | decompose | ground(落地表) | evidence/adjudication(清单) | coverage(门) | 说明 |
|---|---|---|---|---|---|
| **S 固定 SQL** | ❌ | ❌（条款→SQL 手工写死） | ❌ | ❌ | 金标准/确定性基线，无 LLM |
| **A** ReAct+SQL | ✅（即兴） | ❌ | ❌（自由文本记忆） | ❌ | 下界 |
| **B** +清单 | ✅ | ❌ | ✅ | ❌ | 拆「清单」贡献 |
| **C** +清单+落地表 | ✅ | ✅ | ✅ | ❌ | 拆「术语落地」贡献 |
| **D** 全套+覆盖门 | ✅ | ✅ | ✅ | ✅ | **本系统（H2 主线）** |
| **E** 换更大模型 | = D 的模型换成更大 | | | | H2 第二问：门 vs 大模型 |

- **S 固定 SQL**：单独维护每个协议手写 SQL + 固定三态规则（`src/agent/fixed_sql.py`，当前覆盖 PROTO-BP-001），不进 agent 循环。
- A 臂用「无清单的通用 ReAct」：同一组工具，模型自带 scratchpad，不强制三张表、不强制覆盖门。
- E 臂只是换 `model` 参数，逻辑与 D 相同。
- 消融干净：**唯一变量是被启用的状态/覆盖机制**（S 除外，它连 LLM 都不用），工具与数据完全一致。

**实现状态（2026-12-20）**：`--arm D`（全套+覆盖门）、`--arm C`（同流水线无盖门）、`--arm S`（固定 SQL，PROTO-BP-001）已可跑；E = D + `--model <大模型>`；A/B（通用 ReAct 阶梯）未实现，留给实验方按需补。

---

## 7. 里程碑与自测（与数据侧节奏对齐）

| 里程碑 | 内容 | 自测门槛 |
|---|---|---|
| M0（本周） | `state.py` + `tools/*` + toy SQLite | 工具单测：`query` 拒写、截断、超时；`search` 命中/排序 |
| M1（拿 P0 后） | `decompose/ground/retrieve/adjudicate` + `loop` | 对 P0.3 的 5~10 例跑通 D 臂，三态输出合法（含 2 例 insufficient→pending_review） |
| M2 | 覆盖门 + 回退 + 四臂开关 | 构造「漏查」用例：无门组错判 not_met，有门组回退/转人工，验证 H2 机制 |
| M3（P1 后） | 接真实 100 例，跑 A/B/C/D/E | 三指标 + 违反率（insufficient∧¬exhaustive 恒 0） |
| M4 | CAB 工具级评测接入 + 打磨 | 查询/计算/拒答三线正确率进 report |

**每一步的自测都是「可证伪」的**：M2 若覆盖门无法把漏查拉回，就提前暴露 H2 风险，而不是拖到 12-23 写报告才发现。

---

## 8. 风险与退路（本侧）

| 风险 | 应对 |
|---|---|
| 百炼免费额度限流/未开通新模型 | 统一走 `call_llm()` 封装 + 指数退避重试；免费层 RPM 低，注意限并发/加缓存；qwen3.x 需控制台「开通」后切 |
| 模型 SQL 生成质量差 | 提供 `db.schema()` + 少量 few-shot 示例；错误 SQL 返回信息回填让模型重试（限 1 次） |
| 拆条/落地不稳定 | 用 temperature=0 + JSON 输出约束 + 结构化 `predicate/time_window` 辅助字段（数据侧填） |
| 覆盖门规则太硬导致复核率爆表 | 复核率只报告不设硬门槛；若复核率过高，收窄「必查表」或允许 `gap_note` 走 insufficient |
| 模型不按 JSON 出工具调用 | 严格 JSON schema + retry；退路退化为「文本里嵌 SQL」的正则兜底（仅 A 臂） |

---

## 9. 本侧交付清单

- [x] `src/tools/`：terminology、db、sql_guard（含单测）
- [x] `src/agent/`：state、decompose、ground、retrieve、adjudicate、coverage、loop、run（2026-12-20 完成）
- [x] 四臂开关的 arm_config（已实现 D=带覆盖门 / C=无覆盖门；A/B/S/E 待补）
- [x] toy SQLite 自测夹具（不依赖数据侧，先行验证工具）
- [x] `requirements.txt` + `README` 运行说明
- [x] 与评估侧对接 `src/eval/` harness 的输入输出（P0 28 例跑通）

## 10. M1 联调记录（2026-12-20）

- 已实现完整七步闭环：`decompose → ground → retrieve → adjudicate → coverage gate → output`；协议级计划（decompose/SQL）预计算一次，逐患者只跑 SQL + 判定。
- 覆盖门是确定性规则（`coverage.py`）：`not_met/expired/insufficient ⟹ exhaustive=True`，未穷尽就回退补查（`retrieve.supplemental_sql`）。
- SQL 生成加了业务层校验（`retrieve.validate_generated_sql`）：`aggregate=latest` 的 SQL 不得把 `value_filter` 写进 WHERE（否则会把更早的合格记录误当最新），且必须 `ORDER BY ... LIMIT 1`。
- 真实 LLM 联调（2026-12-20：百炼 qwen-turbo 持续 429，临时用 DeepSeek-Flash 跑通；模型名由 env 覆盖）：
  - D 臂（带覆盖门）：P0 28 例 28/28 正确 → harness `unsupported=0, false_exclusion=0, review=2/28`；重跑一次仍 28/28。
  - C 臂（同流水线无覆盖门）：P0 上结果与 D 相同（P0 覆盖本身就穷尽，覆盖门不触发；需要 P1 的「未穷尽」场景才能区分）。
- 测试：63 个 unittest 全通过（含 FakeLLM 在 P0 数据上跑通 D 臂 + harness 指标断言 + S 臂）。
- S 臂（固定 SQL，无 LLM）在 P0 28 例上 28/28 正确。
