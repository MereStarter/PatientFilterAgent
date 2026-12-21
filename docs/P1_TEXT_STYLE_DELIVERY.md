# P1 文书风格增强开发集（20 人）

## 目的和来源

本包将 [P1 原版文本开发集](P1_TEXT_DEV_DELIVERY.md) 的同一批 **20 位患者、86 份文书**改写为多种记录形式，以检验 Agent 面对不同临床叙述形式时能否找到相同证据。原版仍保留，便于做成对比较。输入事实仍全部来自 P1 **可见** Synthea SQLite；没有加入真实患者数据，也没有改动患者、就诊、诊断、测量、保险答复、处方订单或操作事实。Synthea 源码提交为 `0857400eacbbecc5a67c7d05740efa227d22db39`，生成 seed 为 `20261220`，筛查基准日为 `2026-12-15`。

叙述方式参考公开病例的写法，例如 [高血压病例的病史与检查叙述](https://pmc.ncbi.nlm.nih.gov/articles/PMC4840654/)和 [2 型糖尿病病例的连续观察叙述](https://pmc.ncbi.nlm.nih.gov/articles/PMC13052759/)；[PMC-Patients](https://github.com/zhao-zy15/PMC-Patients) 提供了无需申请的病例摘要来源，可用于后续独立的真实病例叙述测试。本包**只参考表达组织方式，没有复制上述病例的文字或医学事实**。发表病例经过编辑，也不是原始电子病历；本包仍是合成文书，不能称为真实去标识化病历。

## 交付文件

- `data/p1_text_style_dev/notes/<patient_id>/*.txt`：给文本 Agent 的输入，共 80 份就诊记录和 6 份出院小结。每位患者的文书数量、对应就诊和文件名与原版一致。
- `data/p1_text_style_dev/manifest.json`：评估侧清单，记录来源哈希、文件哈希和每份文书的 `style_id`。
- `data/p1_text_style_dev/provenance.json`：评估侧来源索引，记录每个事实片段的字符位置和可见库表行主键。
- `scripts/build_p1_text_style.py`、`scripts/validate_p1_text_style.py`：确定性重排脚本与事实保持验收脚本。**Agent 只应读取 `notes/` 的文本**，不得读取清单、来源索引、原库或真值。

风格分别为 `visit_sections`（28 份）、`visit_narrative`（27 份）、`visit_compact`（25 份）、`discharge_sections`（4 份）、`discharge_narrative`（2 份）。它们改变标题、段落、事实顺序和列表写法；出院小结仅来自原版确有住院记录的就诊。比如 [一份连贯叙述的门诊记录](../data/p1_text_style_dev/notes/0547b8b3-8fc9-b430-366e-81e1817dc14b/02_2023-12-26_visit_note.txt)、[一份简短问题式记录](../data/p1_text_style_dev/notes/0547b8b3-8fc9-b430-366e-81e1817dc14b/03_2025-12-30_visit_note.txt)、[一份住院小结](../data/p1_text_style_dev/notes/20919ab9-abba-d859-1152-e01116610d4e/03_2025-02-07_discharge_summary.txt)。

## 生成和验收

在仓库根目录运行：

```text
python scripts/build_p1_text_style.py --source-dir data/p1_text_dev --outdir <空目录>
python scripts/validate_p1_text_style.py --source-dir data/p1_text_dev --styled-dir <生成目录>
python scripts/validate_p1_text_dev.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --removed data/p1/removed.json --outdir <生成目录>
```

改写脚本拒绝覆盖非空目录。已经验收：86/86 份文书发生风格变化，患者、就诊、文书类别及日期与原版一一对应；原版每个事实短语在新版中保留，来源行引用的多重集合逐份一致。新版的 **480 个来源片段**通过可见 SQLite 行归属和观察值检查，引用被遮蔽观察值 **0 条**。改写是确定性的，同一输入重复生成可逐文件核对哈希。

## 实验边界

这是一组**开发样本**，不是新增的独立测试集。它仍可能显得规整，尚未经过临床人员对文书自然度的盲评。处方只表示记录了订单，不自动表示患者服药；“主要保险”只是原记录中的答复，不表示参保资格或报销批准。改写后的文书不新增症状、阴性查体、家庭史、住院经过或出院结局。

当前 Agent 入口仍只接受 SQLite。开发侧需要添加文本检索与句段引用；正式文本实验前应针对**文书可见内容**另建逐条真值，不能直接拿结构化 P1 真值评分。对比原版与风格增强版时，固定同一患者、协议与模型设置，单独报告两组结果。

如果需要更接近医生记录的组织方式，请使用后续的 [临床记录风格开发集](P1_CLINICAL_TEXT_DELIVERY.md)：它把保险移至登记记录，并加入带日期来源的既往测量对照。
