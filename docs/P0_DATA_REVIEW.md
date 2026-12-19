# P0 数据评审（2026-12-19）

> 评审对象：队友 A 的 P0 提交 `5769dd4`（PROTO-BP-001 + ground_truth + 构建脚本 + harness）。
> 评审方式：静态契约核对 + 用重跑的 Synthea 数据实跑两个构建脚本 + harness 正向构造验证。

## 1. 结论

**已交付的协议 / 真值 / 脚本 / harness 结构正确、可跑；但缺两个 sqlite 库本体和 `pilot.properties`，目前无法直接用 P0 数据跑 agent。**

| 交付物 | 状态 | 说明 |
|---|---|---|
| `protocols/PROTO-BP-001.json` | ✅ 可用 | 符合 CONTRACT §5；`src/agent/protocol.py` 可解析；3 条条款（INC-01/INC-02/EXC-01） |
| `data/ground_truth.json` | ✅ 可用 | 符合 CONTRACT §6；28 条记录；criteria 键与协议一致；25 eligible(其中 2 缺证据) / 3 ineligible |
| `scripts/build_synthea_db.py` | ✅ 可跑 | 用重跑 Synthea 57 人 CSV 实测导入成功，外键 0 错 |
| `scripts/build_bp_pilot.py` | ✅ 可跑 | 实测产 25 条真值；独立 SQL 复核 oracle 0 不一致；被删患者在可见库窗口内 SBP 计数为 0 |
| `src/eval/harness.py` | ✅ 可用 | 用按真值构造的 28 行 AgentOutput 实跑通过：unsupported=0、false_exclusion=0、review_rate=0.0714 |
| `data/ehr_full.sqlite` / `data/ehr.sqlite` | ❌ **不在库里** | `.gitignore` 排除且本机没有这两个文件 → 无法在本机跑真实 P0 数据 |

## 2. 阻断项（需要数据侧补）

1. **两个 sqlite 库没传过来**（`data/ehr_full.sqlite`、`data/ehr.sqlite` 被 `.gitignore` 排除，也不在本机）。
   需要：把这两个文件通过非 git 渠道（网盘/发文件）给到，或由我们本地按脚本重建。
2. **`pilot.properties` 没有入库**。`data.md` 第 8 节写了 `-c pilot.properties`，但仓库里没有这个文件，重建命令无法照抄执行。
   需要：把 `pilot.properties` 放进仓库（如 `scripts/pilot.properties`）。
3. **Synthea 版本漂移**：`data.md` 说用源码提交 `0857400`；我们拿到的 `master-branch-latest` release jar（2026-12-18）同 seed `-s 20261215 -p 50 -r 20261215` 得到 **57 人（50 存活 + 7 死）**，不是队友的 **53 人（50+3）**；抽检 8 例中有 4 例数值/最新值不同（另 1 例无窗口内记录）→ **master jar ≠ 他们的 0857400 源码**。要精确复现 P0，需要按 `0857400` 构建，或直接用他们打包的 sqlite。

## 3. 发现并已修正的契约语义问题

- **exclusion 条款的 text 必须写成「排除条件本身」正向陈述**（如「确诊 1 型糖尿病」「最新收缩压 ≥ 140」）。
  `PROTO-BP-001` 与 `ground_truth.json` 的写法正是这个约定（ineligible 例：`EXC-01 = met` 表示「命中排除」）✅。
  但我们在 `protocols/example_protocol.json` 里 EXC-01 写成了「无 1 型糖尿病史」（双重否定），与约定冲突。已修：
  - `docs/CONTRACT.md §4`：新增 status 语义约定 + patient-level decision 规则（pending → ineligible → eligible）。
  - `docs/ARCHITECTURE.md §4`：同步 wording。
  - `docs/DATA_REQUIREMENTS.md`：提示数据侧 exclusion 写正向。
  - `protocols/example_protocol.json` + `data/example_ground_truth.json`：改为「确诊 1 型糖尿病」，eligible 例 EXC-01 改 `not_met`。

## 4. 其他小问题（非阻断）

- `data/p0_import_report.json` 里 `"source"` 是队友本机路径 `C:\Users\醒\Documents\Codex\...`（无隐私敏感度，但机器相关）；建议写相对路径/脱敏。
- `ground_truth.json` 只覆盖 28 位有窗口内 SBP 的患者；可见库中其余 25 位（无窗口内 SBP）没有真值记录。harness 要求每臂输出恰好覆盖真值集，所以 runner 必须按真值患者列表过滤后再跑。P0 可接受；P1 建议把「自然缺失」患者也纳入（若 oracle 可定）。

## 5. 本地已备好的替代

用 master jar 重跑得到的 `synthea_tmp/regen_{full,visible}.sqlite`（57 人 / 25 例真值：24 eligible 其中 2 缺证据、1 ineligible）可直接用于 M1 联调；但**不可替代队友的 P0 真值做验收**。


## 6. 数据侧解决状态（2026-12-19）

以上第 1、2、5 节记录的是评审当时的阻断状态。现已提供 [P0 数据交接说明](P0_DATA_DELIVERY.md)：

- 两份与仓库 `data/ground_truth.json` 匹配的 SQLite 已通过 GitHub Release 附件分发；下载地址、各文件 SHA-256、放置位置和验证方法见交接说明。它们没有进入 Git 历史。
- `scripts/pilot.properties` 已入库；`data.md` 已改为引用它的路径，并写明完整 Synthea 源码提交。
- 原始 P0 使用 `0857400eacbbecc5a67c7d05740efa227d22db39`；滚动版 jar 得到的 57 人替代集仍仅供临时联调，不应与原始 28 例真值混用。
- `data/p0_import_report.json` 的机器专属绝对路径已改为可复现的相对来源说明。


## 7. 仓库直取（数据侧补充）

应数据侧要求，两份合成 P0 SQLite 也已直接纳入仓库 `data/`；队友拉取最新 `main` 即可得到，不必再单独下载 Release。Release 保留为带 SHA-256 清单的备份。该例外只针对 P0 联调库，原始 CSV 和后续正式实验数据仍按数据管理规则处理。
