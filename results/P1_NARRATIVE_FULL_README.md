# P1 主实验完整文书：脚本化生成

## 用途

`build_p1_narrative_full.py` 从**可见** `ehr.sqlite` 逐患者、逐就诊生成文本；一份就诊对应一份临床文书，保险登记另有文书。生成与验证在本地 Python 中批量运行，不需要 Codex 逐份生成或读入全部文书内容。脚本不调用 LLM API。

生成规则对同一患者固定一种书写风格（简洁、叙述、问题导向、缩写）；诊断、药物、操作、观察、免疫接种、就诊日期及人口学信息均由源库逐条写入。大量观察结果保留为文本报告行。`provenance.json` 将每个文本片段连回源行，仅供实验侧核验，不作为 Agent 输入。

## 已生成与核验

| 划分 | 患者 | 就诊文书 | 登记文书 | 可见来源记录核对 | 隐藏观察记录引用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| development | 20 | 1,027 | 269 | 25,097 | 0 |
| test | 106 | 5,035 | 961 | 86,891 | 0 |

开发集位于仓库本地 `results/p1_narrative_full_dev/`；测试集位于工作区 `P1_TEXT_MAIN_NARRATIVE_FULL_106/`。测试集保留独立目录，不向开发侧暴露金标准。旧版完整转写文本仍可用于输入版本对照。

## 复现命令

在仓库根目录，以本机可见库和冻结的患者划分执行：

```powershell
python results/build_p1_narrative_full.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --split development --outdir results/p1_narrative_full_dev
python results/build_p1_narrative_full.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --split test --outdir ..\P1_TEXT_MAIN_NARRATIVE_FULL_106
python results/validate_p1_narrative_full.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --removed data/p1/removed.json --split development --outdir results/p1_narrative_full_dev
python results/validate_p1_narrative_full.py --db data/p1/ehr.sqlite --cohort data/p1/cohort.json --removed data/p1/removed.json --split test --outdir ..\P1_TEXT_MAIN_NARRATIVE_FULL_106
```

输出目录须为空。`--split` 明确隔离开发与测试。验证器检查文件哈希、每条可见事件的来源片段、日期/描述/数值/单位/结束日期、全部就诊覆盖和隐藏行泄漏。

## 解释范围

这版解决的是 **Codex 不逐份写病历、所有可见就诊完整覆盖、可复现与可追溯**。它仍由确定性规则写出，文风变化有限；不能据此宣称达到了真实医生文书的语言分布。若要引入 LLM 的逐就诊改写，可让 Python 脚本调用模型并缓存结果，Codex 只处理校验异常。逐份模型改写需要对所有 7,292 份文书逐条核验，长文书还需分段处理；本版未做这一层。

开发侧提交 `7554211` 已加入自由文本 S/C/D 三臂和检索覆盖门。新文书的固定 S 解析器在本实验分支适配后，使用 20 位 development 患者验证，再对冻结的 106 位 test 患者运行三臂主实验。实验产物见 `results/narrative_main_70567a3/`。
