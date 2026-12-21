# P1 临床记录风格开发集（20 人）

## 为什么另建这一版

[原始文本开发集](P1_TEXT_DEV_DELIVERY.md) 逐行把 Synthea 数据改写成句子；[风格增强版](P1_TEXT_STYLE_DELIVERY.md) 改了标题和段落，但仍像字段清单。本版进一步按临床记录常见的就诊背景、病史、客观数据和订单组织内容，保留有日期的既往测量摘录；保险答复放到独立的登记记录里，不冒充医生写在临床评估中。参考 [SOAP 文书格式说明](https://health.maryland.gov/bacc/Documents/SOAP%20Note%20Template.pdf) 和 [MIMIC-IV-Note 的文书类型说明](https://mimic.mit.edu/docs/iv/modules/note/)，**只借鉴组织形式，没有复制受限病历或公开病例的文字**。

这一版仍是源于 **Synthea 的合成资料**，不是医生实际撰写或真实患者去标识化病历。可见库沿用 Synthea 源码提交 `0857400eacbbecc5a67c7d05740efa227d22db39`、seed `20261220`、筛查基准日 `2026-12-15`。只使用 P1 已公开的 20 位 `development` 患者；测试患者未进入本包。

## 文件

- `data/p1_clinical_text_dev/notes/<patient_id>/*.txt`：**86 份临床记录**，对应原版 80 份就诊记录、6 份有真实住院记录支持的出院摘录。三类门诊写法为 `progress`、`narrative`、`brief`；出院摘录有分节和叙述写法。
- `data/p1_clinical_text_dev/registration/<patient_id>/*.txt`：**51 条登记记录**，承载原文书中的主要保险答复。这是病历可见的答复，**不代表保险权益已核验或报销获批**。
- `manifest.json`：评估侧文件清单、来源哈希、样式和文件哈希；`provenance.json`：评估侧字符位置与可见库行主键。Agent 的文本输入只包括上述 `.txt`，不能读取索引、SQLite 或真值。
- `scripts/build_p1_clinical_text.py`、`scripts/validate_p1_clinical_text.py`：确定性构建和事实核验脚本。

例如 [一份带历史测量的简短就诊记录](../data/p1_clinical_text_dev/notes/0547b8b3-8fc9-b430-366e-81e1817dc14b/03_2025-12-30_visit_note.txt) 对照该患者 2023 年的 HbA1c；[一份有就诊原因的记录](../data/p1_clinical_text_dev/notes/ff4e0397-7911-6919-5932-4075a1e87759/04_2026-12-10_visit_note.txt) 只呈现源库明确记载的原因；[一份出院摘录](../data/p1_clinical_text_dev/notes/20919ab9-abba-d859-1152-e01116610d4e/03_2025-02-07_discharge_summary.txt) 把住院原因、记录的诊断、处方订单与操作分开；[对应登记记录](../data/p1_clinical_text_dev/registration/0547b8b3-8fc9-b430-366e-81e1817dc14b/03_2025-12-30_registration.txt) 单列主要保险答复。

## 来源控制和验收

源材料为 `data/p1_text_dev` 和 P1 **可见** `data/p1/ehr.sqlite`。原文书中的每个诊断、测量、订单、操作和日期在新版临床记录或登记记录中仍能找到。新增内容只有可见库中明确记载的 `reason_description` 与同一患者更早的已选文书测量；既往数据写明原日期，不能误作当日测量。所有句段记录来源表行。没有补造主诉、否定症状、体格检查、医生判断、治疗反应或出院结局；药物只写为**订单**。

在仓库根目录运行：

```text
python scripts/build_p1_clinical_text.py --source-dir data/p1_text_dev --db data/p1/ehr.sqlite --outdir <空目录>
python scripts/validate_p1_clinical_text.py --source-dir data/p1_text_dev --db data/p1/ehr.sqlite --outdir <生成目录>
python scripts/validate_p1_text_dev.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --removed data/p1/removed.json --outdir <生成目录>
```

现有构建得到 **137 个文本文件**（86 临床记录、51 登记记录）和 2 个评估侧索引。事实核验通过，另有 **69 次既往观察值引用**均来自同一患者更早的可见记录；通用来源核验检查 **561 个片段**，被遮蔽观察值引用 **0 条**。重复运行应生成逐字节相同的文件。

## 实验边界

这一版更接近临床记录的组织方式，**不等于真实临床语言分布**。Synthea 缺少多数 HPI、ROS、查体、评估和计划字段，因此不能凑出完整 SOAP 文书或真正的住院经过。真实医生文书的缩写、复制粘贴、矛盾记录及主观叙述也未得到临床人员评估。下一步可由临床背景评审者对自然度与事实保真度做盲评；如果要测真实文本迁移，应另用获准的真实去标识化文书，或把公开病例报告作为独立文本任务。

当前 Agent 仍以 SQLite 为输入，不能直接使用本包。文本筛查实验需要文书检索、跨文件日期判断和句段证据引用，并基于本包的**文本可见内容**重新标注逐条真值。原结构化 P1 真值不得直接拿来评分。
