# P1 真实风格条款 v2（实验用改编）

## 版本边界

`protocols_realistic/` 是新的 text-only 协议集，7 份协议共 28 条。文件名、`protocol_id` 均使用 `-R1` 后缀，避免把旧版冻结真值或旧版实验输出误配到新条款。旧 `protocols_text/`、旧金标准和原实验保持可复现。v2 的筛选基准日为 2026-12-15，条款只向 Agent 提供自然语言文本，不含 `predicate` 或 `time_window` 答案字段。

这批条款参考公开研究登记的**写法和部分可观察条件**，按本项目 Synthea 文书可见字段改编，**不是登记研究的完整原始方案**，也不用于真实招募或保险理赔。参考来源：健康志愿者 [NCT03029806](https://clinicaltrials.gov/study/NCT03029806)、肥胖研究 [NCT04184622](https://clinicaltrials.gov/study/NCT04184622) 与 [NCT03720574](https://clinicaltrials.gov/study/NCT03720574)、高血压研究 [NCT02649426](https://clinicaltrials.gov/study/NCT02649426)、代谢风险研究 [NCT00455403](https://clinicaltrials.gov/study/NCT00455403)。Medicare 两份协议仅以 [CMS NCD 210.12](https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=353&ver=1) 的 BMI 条件为背景，其余为项目预筛/压力测试规则；患者自报 Medicare 不证明 Part B 权益。

## 新增的条款能力

| 能力 | 协议示例 | 具体口径 |
| --- | --- | --- |
| 复合逻辑 | 肥胖 `INC-02`；代谢 `INC-02` | BMI≥30 **或** BMI 27–30 且有诊断；BMI 与收缩压同时达标 |
| 相对时间窗 | 全部研究协议 | 以 `as_of` 为筛选日，写为“筛选前 12 个月 / 90 天 / 6 个月” |
| 洗脱期 | 健康 `EXC-02`；肥胖 `EXC-02`；代谢 `EXC-02` | 区分仍用药、近期停药和完成 8/12 周洗脱 |
| 明确诊断与既往史 | 健康 `EXC-01`；高血压 `INC-02`；代谢 `EXC-01` | “曾有诊断记录”与“筛选时仍有效的诊断记录”分别判断；家族史/待排不算确诊 |
| 文书时间线 | 血压困难集 `INC-02` / `EXC-02` | 不同日期的两次读数与有日期的急诊就诊 |

## 真值与数据可见性

`scripts/build_realistic_truth.py` 只在数据/评估侧读取固定 Synthea 完整库和可见库，输出 `data/p1_realistic/ground_truth.json` 及 development/test 划分。Agent 的模型运行只读 `P1_TEXT_MAIN_NARRATIVE_FULL_106/` 文书和纯术语 SQLite。隐藏的观察记录只有落在相应条款的时间窗内才使该条 `insufficient`；窗口内完全没有相关测量同样标为资料不足。完整库决定 `true_decision`；可见库决定条款状态和 `evidence_sufficient`。两者不应交叉作为 Agent 输入。

日期口径：12 个月从 2025-12-15、6 个月从 2026-06-15、90 天从 2026-09-16、8 周从 2026-10-20、12 周从 2026-09-22 起，均含边界日。最近两次要求不同日期；同日多条按记录编号取最后一条。处方的 `stop` 为空视为仍有效；“停药不足 8 周”按 `stop > 2026-10-20` 计算，恰满 8 周已完成洗脱。

文本完整转写中有 BP、BMI、主要保险、诊断、处方起止和就诊类型。可见源库中 126 人里，近 12 个月有 BMI 的 117 人、收缩压的 116 人、保险调查的 92 人；37 人曾有 lisinopril 处方。当前库没有 phentermine/orlistat 处方，所以肥胖洗脱条款在本队列不会提供阳性对照。没有 Part B 权益、合格医师、服务场所和费用申报记录，因此两份 Medicare 协议仍只是患者级预筛，不能声称完成报销审查。

旧 Agent 的一条款单谓词解析尚不支持这些复合条件、洗脱期和诊断活动状态。新版运行可以衡量当前系统的差距，但应分别报告条款错误和最终裁决，不能把“加载成功”视为语义支持。固定 S 臂是为本新版另写的文书规则基线；它只读文书，遇到缺少近期测量时保守待复核。

P2 CAB 是公开基准的固定题集；不改写 CAB 题目，独立于本协议集复跑。
