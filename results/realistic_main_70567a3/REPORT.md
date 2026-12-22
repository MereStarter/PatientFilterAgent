# 真实风格条款 v2：自由文本 P1 / 困难集与 CAB P2 复跑

## 实验设置

- 代码基线 `70567a3`，数据侧新增 `protocols_realistic/` 的 7 份 `-R1` 文本协议（28 条），原冻结协议与旧实验不改。新条款参考公开 ClinicalTrials.gov 登记的写法，加入复合逻辑、相对时间窗、洗脱期及明确诊断与既往病史区分；规则按 Synthea 可见字段改编，**不等于真实研究的原始方案**。来源、规则边界和字段缺口见 `docs/REALISTIC_PROTOCOLS_V2.md`。
- Synthea 源码提交 `0857400eacbbecc5a67c7d05740efa227d22db39`，seed `20261220`；筛选日 2026-12-15。患者输入为 106 位独立测试患者的 5,996 份完整转写文书；仅术语 SQLite 用于落地，没有患者表。模型为 `qwen3.8-flash`，thinking=false。
- 新版金标准由 `scripts/build_realistic_truth.py` 用完整库与可见库独立生成，Agent 不读取两库或真值。测试集共 742 个患者×协议组合，资料不足 337 个、完整库真值合格 142 个。由于改了条款语义与窗口，旧版真值和旧版分数不可直接沿用。
- S 是为 v2 另写的固定文书规则。其 90 天窗口实现错误在全量评分核查时发现，已按预注册条款修正，再在 20 位开发患者验证并重新运行测试集；此过程属于**测试后修正实现**，报告 S 为规则上限参考，不把它作为未调参的盲测结果。C 是无覆盖门 Agent，D 是有覆盖门 Agent；C/D 分别调用模型，不是共享首次抽取的严格配对消融。

## 正式测试集结果

| 测试集 | 臂 | 裁决符合新版真值 | 条款状态符合真值 | 无依据裁决率 | 错排除率 | 复核率 | 覆盖违规病例 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| P1，424 组合 | S | 424/424 | 1802/1802 | 0/166 | 0/95 | 166/424（39.15%） | 0 |
| P1，424 组合 | C | 337/424 | 1571/1802 | 0/166 | 0/95 | 243/424（57.31%） | 11 |
| P1，424 组合 | D | 334/424 | 1570/1802 | 0/166 | 0/95 | 247/424（58.25%） | 0 |
| 困难集，318 组合 | S | 318/318 | 1166/1166 | 0/171 | 0/47 | 171/318（53.77%） | 0 |
| 困难集，318 组合 | C | 251/318 | 1041/1166 | 0/171 | 0/47 | 235/318（73.90%） | 99 |
| 困难集，318 组合 | D | 251/318 | 1039/1166 | 0/171 | 0/47 | 236/318（74.21%） | 0 |

无依据裁决率以 337 个资料不足组合为分母（上表按集分为 166、171）；错排除率以 142 个完整库真值合格组合为分母（95、47）。C/D 仍有大量其他类型错误，特别是过度待复核，因此不能只看两项零值。D 对 161 条截断条款完成补查，把覆盖违规从 110 个病例降为 0，但整体裁决符合数由 C 的 588/742 变为 D 的 585/742，没有表现出准确率提升。

## 主要错误与解释范围

- 常规集错误主要在肥胖复合条件：C/D 各有 61 个该协议的最终裁决错误。困难集错误主要在代谢协议：C/D 各 61 例。协议计划中的代谢 `INC-02`（BMI 与血压都达标）未生成单一可执行谓词；现有每条只解析一个主要谓词，不能完整表达复合逻辑和停药洗脱。
- 本版 12 个月窗口比旧版 3 年窗口更容易没有近期测量。可见文书无窗口内测量时金标准设为 `insufficient`，这使真实风格测试更重视资料不足路径，也使复核率高于旧版。数据仍是 Synthea 确定性转写，不代表真实医生文书语言分布。
- 覆盖账本的 `exhaustive=true` 是对已给文书检索范围的声明；D 覆盖违规为 0 不证明找齐了所有临床相关证据。S 的满分反映预注册规则与同源合成文书，不能推广到未知协议或外部病历。

## P2 CAB（独立工具级）

CAB 固定 `test` 60 题保持原题，当前代码另行重跑并独立复算：查询 **6/20**、计算 **20/20**、拒答 **19/20**，合计 **45/60**。输出在 `results/cab_p2_realistic_recheck/`。P2 不使用 v2 条款或 Synthea 文书，也不与患者级三项指标混算。模型仅接收公开题面和数据库 schema，SQL 查询在本地执行，数据库行不送给模型。

## 产物与复核

- `data/p1_realistic/{ground_truth,development_truth,test_truth}.json`：新金标准与患者划分。
- `results/realistic_main_70567a3/{S,C,D}.jsonl`：每臂各 742 个输出；`p1_summary.json`、`p1_hard_summary.json`、逐例 CSV 和错误清单可复核。
- `results/cab_p2_realistic_recheck/{case_scores.csv,summary.json}`：P2 的逐题得分和汇总。逐题表含题号、类别及得分。带查询返回值的原始输出保存在本地。
- `scripts/build_realistic_text_protocols.py`、`scripts/build_realistic_truth.py`、`results/run_realistic_fixed.py` 和 `results/run_narrative_main_scd.py` 可复现构建/运行。千问接口中途因账户状态拒绝调用，恢复后从 D 臂检查点续跑；输出文件最终各 742 条。

在仓库根目录复算 P1 保存的输出无需调用模型。以下命令用单独目录保存复算产物。

```powershell
New-Item -ItemType Directory -Force results/p1_realistic_recomputed | Out-Null
Copy-Item results/realistic_main_70567a3/S.jsonl,results/realistic_main_70567a3/C.jsonl,results/realistic_main_70567a3/D.jsonl results/p1_realistic_recomputed/
python results/summarize_narrative_main.py --outdir results/p1_realistic_recomputed --truth data/p1_realistic/test_truth.json
```

生成患者输入的命令见 [完整文书构建说明](../P1_NARRATIVE_FULL_README.md)。模型复跑时用 `--protocols-dir protocols_realistic`，并用 `--db` 指向只包含 `terminology` 表的 SQLite。
