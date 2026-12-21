# P1 自由文本病历开发样本（20 人）

## 用途与边界

这是在原 P1 **20 位开发患者**上增加的英文自由文本输入层，供开发侧尝试“读多份病历文书→寻找证据→逐条预筛”。它没有替换原结构化 P1 实验，也不是新的盲测结果。选择英文是为了与美国 Synthea 病历背景一致。文书使用模板把**已有可见 SQLite 行**组织成叙述；没有从真实患者病历复制文本，也没有让模型编造症状、治疗经过或出院结局。

源病历为 `data/p1/ehr.sqlite`，Synthea 源码提交 `0857400eacbbecc5a67c7d05740efa227d22db39`、生成 seed `20261220`、基准日 `2026-12-15`。可见库 SHA-256 为 `ddd460c41d7cc379ef2d496326287ebf6bc4f8c79dd590702aac1cddc292e81e`。构建脚本**只读可见库**，不会触及完整 oracle 库。患者划分来自 `data/p1/cohort.json` 的 `development`，不包括 106 位测试患者。

## 文件与内容

`data/p1_text_dev/notes/<patient_id>/*.txt` 是给 Agent 的输入。共 **86 份文书：80 份就诊记录、6 份简短出院小结**；每人至少 4 份，部分住院患者有第 5 份。文书按日期分开，包含就诊类别、源库有记载的诊断、收缩压、BMI、HbA1c、自报主要保险、处方订单和操作。只有真实存在 `inpatient` 就诊、结束日期及足够关联事实时才生成出院小结。出院小结不补写源库缺少的主诉、住院经过细节或出院医嘱。文书是可追溯的**合成叙述**，不能误称为医生实际撰写的记录。

`manifest.json` 是交接清单，列出患者、文书日期/类别、路径和 SHA-256。`provenance.json` 是**评估侧**的来源索引：每段文字对应的 `encounter_id` 或表行主键及字符位置。Agent 的文本输入**只能是 `notes/` 中的 `.txt`**，不得读取 manifest、provenance、原始 SQLite 或 P1 真值。原始 `.sqlite` 仍按 [P1 数据交付](P1_DATA_DELIVERY.md) 下载，不入 Git。

例如 [一份住院小结](../data/p1_text_dev/notes/20919ab9-abba-d859-1152-e01116610d4e/03_2025-02-07_discharge_summary.txt) 中的骨髓移植操作来自该次住院的 `procedures` 行；[一份常规就诊记录](../data/p1_text_dev/notes/0547b8b3-8fc9-b430-366e-81e1817dc14b/03_2025-12-30_visit_note.txt) 把血压、BMI 和 HbA1c 写在同一段。文书类别参考真实自由文本病历的就诊与出院记录形式；[MIMIC-IV-Note](https://mimic.mit.edu/docs/iv/modules/note/) 仅用于理解文书类型，没有复制其受控数据。

## 生成与验收

在仓库根目录取得 P1 可见库后运行：

```text
python scripts/build_p1_text_dev.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --outdir <空目录>
python scripts/validate_p1_text_dev.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --removed data/p1/removed.json --outdir <生成目录>
```

构建器在输出目录非空时拒绝覆盖。验收器检查患者集合、文书哈希、日期、字符位置、原始行归属及观察值；现有样本 **480 个有来源的文本片段全部通过**，引用既有删减行 **0 条**。使用同一输入两次独立生成，88 个文件（86 份文本及 2 份索引）逐字节相同。4 位开发患者在原 P1 中被删去近期收缩压，这些行不会通过文本重新泄露；更早且仍可见的记录若被选入文书，仍需按日期判断。

## 接入与下一步评测

当前 `src/agent/` 以 SQL 表为检索目标，尚不能直接把这些 `.txt` 作为病历输入。开发侧需要新增文书读取、按患者与日期检索、句段级证据引用、否定与历史/当前状态解析，再交给现有三态裁决。建议先在这 20 人上调试，并用 `provenance.json` 核对引用位置。

**不要直接把原 P1 `ground_truth.json` 当作文本版评分真值。**每人只展示部分就诊文书，某些结构化证据可能没有写入文书。正式文本实验前，应逐条标注“文本里是否有足够证据”，另建完整/可见文本对、封存新测试患者及独立真值；否则会把文书选择造成的信息缺失误算为 Agent 错误。这批开发样本也未验证自然语言风格与真实医生笔记的相似程度。

同一批患者另有 [临床记录风格开发集](P1_CLINICAL_TEXT_DELIVERY.md)，将保险答复放入登记记录并加入带日期来源的既往测量摘录。本原版是其可复现的源文本和事实对照。
