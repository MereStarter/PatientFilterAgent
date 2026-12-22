# 真实纵向病例生成与任务真实性：文献调研与对本项目的建议

日期：2026-12-22
背景：本项目当前数据是 Synthea 合成 EHR + 确定性完整转写（`data/p1_text_dev_complete`）。
团队成员提出「任务不够真实」。本文调研「真实纵向病例/纵向临床文书如何生成、如何评估、真实任务长什么样」，
并给出对本项目的可执行建议。

---

## 0. 结论先行

1. **这是一个非常活跃的研究方向**，大致四条路线：
   - **规则/agent 模拟器**：Synthea 等（可解释、结构化、可开放共享，但模块有限、模板化、缺真实文书）；
   - **深度生成模型**（GAN / 自回归语言模型 / 扩散）：EHR-M-GAN、HALO、PromptEHR、EHRDiff 等，
     生成结构化编码/时序轨迹，统计保真高，但不生成自然文书，且「统计保真 ≠ 临床一致」；
   - **LLM 合成临床文本 / 纵向文书流水线**（2024–2026 快速出现）：从结构化患者 → 旅程事件 → 笔记生成
     → LLM 校验 → 风格/噪声增强；也开始出现带完整 provenance、医生盲评的近真实纵向基准；
   - **真实去标识化纵向数据**：MIMIC-IV / MIMIC-IV-Note（需 PhysioNet 资质）；临床试验匹配类研究
     （TrialGPT、PRISM 等）明确强调真实 EHR 与自然语言条款的复杂性。
2. **关键教训：统计保真不等于临床真实。** 2026 年的 Coogee 工作用 MIMIC-IV 生成 18,071 条轨迹，
   临床事件概率与真实数据相关 R²=0.99、平均偏差≈0，但 3 位临床医生抽查 20 条记录发现
   **45–60% 存在临床不一致**（如禁忌用药）；加入 LLM 审计后才把差异效应量降下来。
3. **对「任务不够真实」的判断：方向是对的，但要拆成两层看**：
   - **数据层**：Synthea 的轨迹/文书确实不像真实病历（文书是模板转写、没有真实医生书写噪声与省略）；
   - **任务/基准层**：真实预筛条款是自然语言、复合逻辑、相对时间窗、含糊表述；真实文书里信息缺失/矛盾/
     否定/历史与当前混杂。只把结构化行改写成句子，任务难度和真实感仍不够。
4. **不建议课程项目推倒重来**：现有「完整转写 + 可验证真值」仍是很好的**机制验证基线**（覆盖门/三态/确定性裁决）。
   建议**双轨**：
   - 轨道 A（保留）：结构化完整文本 → 证明机制、回归、可复现；
   - 轨道 B（新增小型真实感集）：按文献里最贴近的 NHS/LLM 纵向笔记流水线，基于现有结构化轨迹生成
     少量带风格/噪声/省略/时间指代的自然文书 + 更真实的条款文本；或引入外部真实/医生验证基准做外部效度检验。
   报告中明确不要把轨道 A 的结果说成「真实临床性能」。

---

## 1. 规则模拟器：Synthea 的定位与已知局限

- **Synthea**（Walonoski et al., JAMIA 2018, doi:10.1093/jamia/ocx079）：开源患者生命周期模拟器，
  最初建模美国初级保健最常见 10 个就诊原因 + 10 个最高疾病负担慢病模块；输出 FHIR/CCDA 等标准格式。
  优点：可扩展、可大规模、无隐私问题、结构完整、有明确规则因果链。
- **临床质量差异**：Chen et al., BMC Med Inform Decis Mak 2019（doi:10.1186/s12911-019-0793-0）
  用临床质量指标验证 Synthea 的 120 万 Massachusetts 队列：结直肠癌筛查符合率 63%，而公开报告
  Massachusetts 77.3%、全美 69.8%；其它质量指标也与真实报告存在差异 → 说明 Synthea 的
  「就诊/筛查/治疗行为分布」并不等价于真实医疗实践。
- **模块开发瓶颈**：JAMIA Open 2026「Leveraging generative AI to enhance Synthea model development」
  （doi:10.1093/jamiaopen/ooaf123）：作者需要手写/维护疾病模块，LLM 辅助 4 阶段生成疾病模块可提高
  需求满足度，但专家评审发现最终模型仍有结构缺陷 → Synthea 的疾病覆盖和路径复杂度是长期限制。
- **Synthea 生成的基准可能「又薄又模板化」**：arXiv 2608.06265（2026）
  「Improving the Realism of Synthetic Clinical Benchmarks Under Utility Constraints」：
  一个基于 Synthea 的 care-gap 基准出现 sampled-pair missingness 79.44%、
  仅 12.75% 行可操作、38.94% 患者没有任何可操作指标、top-3 token 集中度 100%；
  简单加密数据仍保留模板化；且「内部真实感」与「对运营参考的保真度」是不同目标。
- **NHS 纵向笔记流水线的经验**：arXiv 2606.26879（2026）明确说 Synthea 只用来生成最开始的
  患者人口学/基本信息，后续住院旅程与临床文书全部由 LLM 生成——因为 Synthea 本身没有真实文书层，
  也不模拟真实医生书写差异。

**对项目的含义**：当前 `complete` 文本是「结构化轨迹的确定性转写」，不是「医生写的病历」。
它保留了 Synthea 的模板化和规则性（每行固定句式、完整罗列全部行、无省略/无噪声/无书写人差异），
这与真实临床文档分布差距明显。Synthea 的原始设计本来就不以自然语言文书为目标。

---

## 2. 深度生成模型（结构化纵向 EHR 轨迹）

这些方法在「统计/预测效用」上很强，但基本只生成**结构化编码/时序**，不直接生成自然临床笔记：

| 方法 | 出处 | 要点 |
|---|---|---|
| EHR-M-GAN | npj Digit Med 2023, doi:10.1038/s41746-023-00834-7 | GAN 同时生成混合类型（连续+离散）时序 EHR；3 个 ICU 库 141,488 患者；下游预测可获益 |
| HALO | Nat Commun 2023, doi:10.1038/s41467-023-41093-0 | 分层自回归语言模型生成高维纵向编码 EHR（codes→visits→records）；编码概率 R²>0.9，下游模型接近真实数据 |
| PromptEHR | EMNLP 2022, doi:10.18653/v1/2022.emnlp-main.185 | 用 prompt learning 条件生成纵向 EHR 序列 |
| EHRDiff | TMLR 2024, arXiv:2303.05656 | 扩散模型做真实感 EHR 合成 |
| 扩散时序 EHR | JAMIA 2024, doi:10.1093/jamia/ocae229；ScoEHR 2023；Guided Discrete Diffusion TMLR 2025 | 隐私保护时序生成、连续时间/离散扩散等变体 |

**关键警示**：
- arXiv 2603.06720（2026）「From Statistical Fidelity to Clinical Consistency: Scalable Generation
  and Auditing of Synthetic Patient Trajectories」：MIMIC-IV 训练，约 32,000 类临床事件，生成 18,071
  条轨迹；统计一致性极好（R²=0.99、bias≈0），但临床医生抽查 20 条发现 45–60% 有临床不一致；
  LLM 审计模块把 real-vs-synthetic 的 Cohen's d 从 0.59–1.60 降到 0.18–0.67；下游模型匹配或超过真实训练；
  MIA 隐私检测 F1=0.51（≈随机）。→ **高统计保真 ≠ 临床一致；生成后审计是必须的**。
- 评估方法：Achterberg et al., BMC Med Res Methodol 2024（doi:10.1186/s12874-024-02304-4）：
  合成纵向 EHR 评估需覆盖低维投影相似、真实/合成判别器、TSTR（合成训练/真实测试）、属性推断隐私；
  Yan et al., Nat Commun 2022（doi:10.1038/s41467-022-35295-1）：多维度 benchmark，utility–privacy
  trade-off，且没有方法在所有维度都最好；Zamzmi et al., Communications Engineering 2025
  （doi:10.1038/s44172-025-00450-1）：7Cs scorecard；JAMIA 2025 scoping review（doi:10.1093/jamia/ocaf082）
  与开源 SynthEHRella；BMC 2025 系统综述（doi:10.1186/s12911-025-03326-8）115 篇；
  JBI 2026「Evaluation of temporal preservation in synthetic longitudinal patient data」
  （doi:10.1016/j.jbi.2026.105074）：边际分布相似可能掩盖协方差/个体轨迹差异，需多维时序指标。

**对项目的含义**：若目标是「真实纵向病例」本身，深度生成模型可做结构化轨迹，但需要真实数据训练
（MIMIC 等，受控访问）和大量 ML 工程，且无法自动得到自然语言病历；不适合课程项目短期替换。

---

## 3. LLM 生成纵向临床文书（最贴近「如何生成真实纵向病例」）

### 3.1 NHS England 的纵向合成临床笔记流水线（强烈推荐参考）

Poulett et al., arXiv 2606.26879（2026）
「A Pipeline for Generating Longitudinal Synthetic Clinical Notes Using Large Language Models」
（NHS England Data Science；代码 `nhsengland/synthetic_clinical_notes`，数据 Hugging Face
`NHSEDataScience/synthetic_clinical_notes`）：

五个阶段（从结构化 → 半结构化 → 非结构化）：
1. **Generate Patients**：Synthea UK 只用于第一步患者基本信息（年龄/性别/地址等），LLM 补全姓名、
   联系人、过敏史（按人群患病率采样，避免「总是青霉素过敏」）；
2. **Generate Admissions**：抽样入院原因（可选列表/按性别年龄分层），LLM 生成专科/病房/当前用药/
   既往史，估计住院天数；
3. **Generate Patient Journeys**：先用 LLM 生成「简单旅程」事件序列（入院、查房、手术、上级医师复核等，
   只有类型/日期/摘要），**LLM validator 检查真实感并可重写**，再逐事件补充细节（人员、描述、下一步决策）；
   长旅程截断用续写检测；
4. **Generate Clinical Notes**：对每个事件生成一份笔记，prompt 包含患者信息、截至当前事件的完整旅程、
   笔记类型模板；**Clinical Personas（书写人风格）**：concise / narrative / bullet points / note /
   abcde 等，同一人员在全旅程风格一致；**LLM validators 循环校验 faithfulness**（笔记是否忠实覆盖事件）；
5. **Augment Clinical Notes**：按人员加缩写、真实拼写错误（python `typo` 包：相邻字符交换、键盘邻近
   替换、删字、双空格）、签名等。
- 数据：70 位患者 × 20–50 份笔记（全住院旅程；50 成人 + 20 儿童）；Silver 数据集（已发布，无
  临床医生复核；Gold 需要额外临床复核，目前尚未发布）。还提供 readability/LLM-as-judge 的评估流水线。

**可直接借用**：把现有 complete corpus 的每个 encounter/event 当作「简单旅程」，用 LLM 渲染成不同
书写人风格/结构/详略的笔记，加 LLM faithfulness 校验与缩写/拼写噪声；保留 event→note 的 provenance，
从而保留可验证真值。这正是队友当前「确定性模板转写」和真实文书之间缺的那层。

### 3.2 可验证真值 + 医生盲评的纵向基准：Synthetic Hospital

Park, Chen, Dettmers, arXiv 2609.30027（2026）
「Synthetic Hospital: An Open, Verifiable, Physician-Validated Longitudinal EHR Benchmark」：
- 1,268 位纵向患者、5,602 次就诊；全部由公开医学教育材料构造（无 PHI），每条诊断/发现/时间关系
  映射到 ICD-10-CM / SNOMED CT / LOINC，并有完整 provenance 链回到来源教材；
- 提供模拟医院记录系统（标准互操作 API、角色权限、function-calling 接口）；
- **医生盲评把合成记录与真实病历区分开，准确率仅 53%（接近随机）** → 表面真实性很高；
- 10 个前沿/开源模型在 longitudinal problem list 重建上最好 severity-weighted F1 0.73
  （与 7 位医生均值持平，但远低于最佳医生 0.89），总结病历时平均漏掉约一半临床相关发现。
- 意义：证明「可开放共享 + 可验证 ground truth + 高表面真实性」的纵向 EHR 基准是可行的；
  并且真实临床任务（纵向问题列表重建）远比单值阈值难。

### 3.3 其他 LLM 合成临床文本工作

- **Generation of synthetic clinical text: systematic review**（npj Digital Med 2026,
  doi:10.1038/s41746-026-03438-z）：87 篇；LLM prompting 是主流（40 篇），GPT 系 63 篇（ChatGPT 47）；
  评估以 utility 为主（52 篇），其次 similarity/privacy/structure；用途集中在数据增强与临床文档。
- **SynthMedic**（J Biomed Inform 2025, doi:10.1016/j.jbi.2025.104906）：LLM 以 Merck Manuals 为事实
  锚点生成 900 份 9 类疾病 discharge summary，用知识图谱自动纠错；人工专家评估可信/事实准确
  （SUS 94.35%、faithfulness 93.65%）。
- **Prostate cancer progress notes**（medRxiv 2026, doi:10.64898/2026.05.25.26354027）：
  109 份西班牙语公开病例报告 → LLM 生成 EHR 风格 progress note；用 NER + 规则抽取 PSA/Gleason 等
  实体，比较 plain vs entity-enriched prompt、zero/few-shot；词汇重叠指标与语义/临床质量判断并不一致；
  强调需要 expert clinical review 与 entity preservation 评价。
- **Publicly Shareable Clinical LLM Built on Synthetic Clinical Notes**（ACL Findings 2024,
  doi:10.18653/v1/2024.findings-acl.305）；**Towards Automatic Generation of Shareable Synthetic
  Clinical Notes Using Neural Language Models**（ClinicalNLP 2019, doi:10.18653/v1/w19-1905）：
  早期/合成文本用于临床语言模型训练。
- **Data-to-label / label-to-data**（EMNLP Findings 2023, doi:10.18653/v1/2023.findings-emnlp.474）：
  LLM 生成临床数据增强的两种方向。
- **Improving the Realism of Synthetic Clinical Benchmarks Under Utility Constraints**（arXiv 2608.06265）：
  即使通过 utility 检查的合成临床 benchmark 仍可能结构上不真实；提出 utility-constrained realism
  改进，并提醒「模板化」不会因简单加数据量消失。

### 3.4 数字孪生/虚拟患者（相关但目标不同）

- TWIN（KDD 2023）、TWIN-GPT（ACM TOMM 2024）：个体化临床试验 digital twin 生成；
- Lancet Digital Health 2025 综述：digital twins / synthetic patient data / in-silico trials 在小儿试验的
  机会与局限（隐私、验证、监管）。
- 这类工作聚焦「预测个体对治疗的响应/合成对照组」，不是面向资格预筛的自然语言纵向病历，但术语与
  评估思路可参考。

---

## 4. 真实任务长什么样：临床试验匹配与纵向推理的文献

- **TrialGPT**（Jin et al., Nat Commun 2024, doi:10.1038/s41467-024-53081-z）：
  zero-shot 患者-to-试验匹配三段式（检索→逐 criterion 患者资格判断→排序）；
  在 3 组队列、>75,000 条试验标注上评估；人工评估 1,015 个 patient-criterion 对准确率 87.3%；
  用户研究显示筛选时间减少 42.6%。说明真实任务是 **criterion-level、证据/理由可追溯**，而不是单值规则。
- **PRISM**（Gupta et al., npj Digit Med 2024, doi:10.1038/s41746-024-01274-7）：
  明确批评此前方法「confined to constrained, often synthetic, datasets that do not adequately
  mirror the complexities encountered in real-world medical data」，并用真实世界 EHR 验证。
- **Zero-Shot Clinical Trial Patient Matching with LLMs**（NEJM AI 2024, doi:10.1056/aics2400360）：
  手动筛选可耗约 1 小时/患者，难点在于理解非结构化记录与复杂资格条款。
- **Retrieval-Augmented LLMs for Evidence Localization in Clinical Trial Recruitment from
  Longitudinal EHR Narratives**（arXiv 2604.05190, 2026）：在纵向 EHR 叙述中做证据定位，直接对应
  「从长病历中找哪句话支持哪条条款」。
- **TIMER**（npj Digit Med 2025, doi:10.1038/s41746-025-01965-9）：LLM 在纵向临床记录的时间推理上
  仍显著不足，提出 temporal instruction modeling & evaluation——说明「跨时间线推理」是真实核心难点。
- **MedAgentBench**（NEJM AI 2025, doi:10.1056/aidbp2500144）、**Agent Hospital**（arXiv 2405.02957）、
  **AgentClinic**（npj Digit Med 2026, doi:10.1038/s41746-026-02674-7）：虚拟 EHR/模拟临床环境，
  说明社区也在建「agent 可交互的真实感环境」，但这种环境同样需要注意任务/真值的可验证性。
- **真实去标识化数据**：MIMIC-IV（Johnson et al., Sci Data 2023, doi:10.1038/s41597-022-01899-x）
  包含去标识化 free-text clinical notes；MIMIC-IV-Note（PhysioNet， credentialed access）。
  限制：需要资质/DUA/CITI 培训；ICU/住院偏重；且真实病历只有「被记录的内容」，
  没有完整 oracle（Synthetic Hospital 的动机之一）。同系列数据用于真实世界 trial matching
  （如 PRISM）。

**对项目的含义**：
- 现有 P1 条款（单值阈值、日期都明写、编码在文本或结构化字段里）比真实 trial criteria 简单太多；
- 真实任务的核心是：自然语言条款解析、criterion-level 证据定位、时间线推理、对「未记录 ≠ 不符合」
  的不确定性处理——这其实与我们 agent 的三态/覆盖账本方向一致，但需要更真实的条款和文书来检验。

---

## 5. 如何评估「够不够真实」：文献里的现成清单

1. **统计/分布层**：低维投影相似、真实/合成分类器 AUC、TSTR 下游性能、隐私风险（属性推断/MIA）
   —— Yan 2022; Achterberg 2024（BMC）；JAMIA 2025 SynthEHRella。
2. **时序结构层**：边际 / 协方差 / 个体轨迹 / 测量过程（不规则采样、频率、精度）四个层级，
   不能只看边际分布 —— JBI 2026（doi:10.1016/j.jbi.2026.105074）。
3. **临床一致性层**：指南/禁忌/因果一致性；用 LLM 审计 + 临床医生抽查（Coogee 2026：统计 R²=0.99
   仍有 45–60% 记录被医生判不一致）。
4. **文书真实感层**：书写风格多样性、结构/缩写/拼写噪声、省略与冗余、读者盲评
   （Synthetic Hospital 医生判别 53%；NHS 流水线 personas + typos + validators）。
5. **任务/基准层**：是否使用真实来源条款（ClinicalTrials.gov 等）、criterion-level 标注、
   证据可追溯、可验证 ground truth（provenance 链）、难度是否接近临床医生上限
   （Synthetic Hospital 最好模型 F1 0.73 vs 最佳医生 0.89）。
6. **Scorecard/报告规范**：7Cs scorecard（Zamzmi 2025）；说明用途、生成方式、验证级别
   （NHS 的 Bronze/Silver/Gold）。

---

## 6. 对本项目的可执行建议（按成本/优先级）

### 先重新定位（零成本，立刻可做）
- 在报告/答辩里把现有 `p1_text_dev_complete` 明确定位为：
  **「完整、可验证、但模板化的合成轨迹文本基线」**，用于验证机制（三态、确定性裁决、覆盖门、
  文本检索/证据链），不宣称临床文书真实感或真实临床性能。
- 把「任务真实性」作为独立局限/未来工作章节，引用上述文献说明：
  - Synthea 质量指标与真实有差（Chen 2019）；
  - 统计保真 ≠ 临床一致（Coogee 2026）；
  - PRISM 明确指出合成 constrained 数据不反映真实复杂性 → 需要真实 EHR/真实条款；
  - 真实 trial matching 核心是 criterion-level 自然语言与时间推理（TrialGPT/TIMER/PRISM）。

### 低成本升级（课程周期内可行，推荐做「小样本真实感集」）
参考 NHS 流水线（arXiv 2606.26879），不改数据schema与真值框架：

1. **结构化轨迹 → LLM 渲染自然纵向笔记**（只对现有 20 dev 或再选 10–20 人）：
   - 以现有 complete 事件为 ground-truth timeline，按 encounter 生成 progress note / narrative /
     brief / discharge summary 等 2–3 种风格；引入书写人 persona（简洁/叙述/要点/缩写），
     同一医生全旅程风格一致；
   - 允许历史摘录（`Earlier chart excerpt (date)`）、省略/冗余、否定（family history、`rule out`、
     `history of`）、不确定表述（`possible`, `cannot exclude`）、药物 start/stop；
   - 加缩写/拼写错误/签名（python `typo` 包），但保留 **event/provenance 映射** 以便构造文本可见真值；
   - 加 **faithfulness validator 循环**（LLM 检查每条笔记是否忠实于事件；人工抽查少量）。
2. **更真实的条款文本**：从 ClinicalTrials.gov 或类似来源选 3–5 个真实研究方案，
   改写/简化出可核验的条款：复合逻辑（and/or）、相对时间窗（「筛选前 4 周内」）、洗脱期、
   「既往诊断」vs「当前活动」、检查值阈值+单位、缺失处理；保留条款原文（不写编码）。
   （可参考 TrialGPT 的 criterion-level 标注方式；预筛任务评估在 criterion 级别做。）
3. **更真实的缺失/噪声机制**（不是只删行）：
   - 信息性缺失（未开检查/外院记录/患者未回答/不同文书摘录不一致）；
   - 同一事实多处重复/冲突（不同日期、转述误差），需要 agent 判断取哪个；
   - 只出现在自由文本而结构化里没有（或反之）；
   - 真值标注分开：「完整记录真值」vs「文本可见真值」vs「是否足以判断」。
4. **小型盲评/评估**：让 1–2 位有临床背景的人或外部 LLM 盲评「像不像真实病历」、抽查
   hallucination/omission；报告风格多样性、时间一致性、可读性；参照 NHS Bronze/Silver/Gold 分层。

### 中成本 / 外部效度
- **真实去标识化数据一小块**：MIMIC-IV / MIMIC-IV-Note（需 PhysioNet credentialing）或
  Synthetic Hospital（2026，开放可验证真值 + 医生盲评；其 problem list 任务）做少量外部验证，
  哪怕只做 20–50 例人工标注的 criterion-level 测试，也能极大提升外部效度。
  - 注意 MIMIC 偏 ICU/住院、且真实病历没有完整 oracle，只能对「文本可见真值」评估。
- 深度生成模型（PromptEHR/HALO/EHRDiff/EHR-M-GAN）适合生成结构化轨迹，但训练需真实数据与 ML 投入；
  且生成后需要临床审计（Coogee 结论），课程项目性价比低。

### 评估清单（可直接写进报告）
- 数据真实感：风格/结构多样性、缺失/冲突结构、盲评判别率、医生/LLM 一致性审计；
- 时序指标：边际/协方差/个体轨迹/测量过程（JBI 2026）；
- 任务真实感：真实条款来源比例、criterion-level 标注、时间推理/否定/含糊表述覆盖；
- 可验证性：provenance 链 & 文本可见真值；
- 下游效用：TSTR / 下游任务表现 + 隐私风险（按用途选择 Yan 2022 / Achterberg 2024 指标）。

---

## 7. 参考文献（按本文出现顺序，含 DOI/arXiv）

1. Walonoski J. et al. Synthea: An approach, method, and software mechanism for generating synthetic
   patients and the synthetic electronic health care record. JAMIA 2018. doi:10.1093/jamia/ocx079
2. Chen J. et al. The validity of synthetic clinical data: a validation study of a leading synthetic
   data generator (Synthea) using clinical quality measures. BMC Med Inform Decis Mak 2019.
   doi:10.1186/s12911-019-0793-0
3. JAMIA Open 2026. Leveraging generative AI to enhance Synthea model development.
   doi:10.1093/jamiaopen/ooaf123
4. arXiv:2608.06265 (2026). Improving the Realism of Synthetic Clinical Benchmarks Under Utility
   Constraints. doi:10.48550/arXiv.2608.06265
5. arXiv:2606.26879 (2026). A Pipeline for Generating Longitudinal Synthetic Clinical Notes Using
   Large Language Models. doi:10.48550/arXiv.2606.26879
   （代码 github.com/nhsengland/synthetic_clinical_notes；数据 Hugging Face
   NHSEDataScience/synthetic_clinical_notes）
6. arXiv:2609.30027 (2026). Synthetic Hospital: An Open, Verifiable, Physician-Validated
   Longitudinal EHR Benchmark. doi:10.48550/arXiv.2609.30027
7. arXiv:2603.06720 (2026). From Statistical Fidelity to Clinical Consistency: Scalable Generation
   and Auditing of Synthetic Patient Trajectories (Coogee). doi:10.48550/arXiv.2603.06720
8. Li J. et al. Generating synthetic mixed-type longitudinal electronic health records for
   artificial intelligent applications (EHR-M-GAN). npj Digit Med 2023. doi:10.1038/s41746-023-00834-7
9. Theodorou B., Xiao C., Sun J. Synthesize high-dimensional longitudinal electronic health records
   via hierarchical autoregressive language model (HALO). Nat Commun 2023. doi:10.1038/s41467-023-41093-0
10. PromptEHR: Conditional Electronic Healthcare Records Generation with Prompt Learning. EMNLP 2022.
    doi:10.18653/v1/2022.emnlp-main.185
11. EHRDiff: Exploring Realistic EHR Synthesis with Diffusion Models. TMLR 2024.
    doi:10.48550/arXiv.2303.05656
12. Reliable generation of privacy-preserving synthetic electronic health record time series via
    diffusion models. JAMIA 2024. doi:10.1093/jamia/ocae229
13. Achterberg J., Haas M.R., Spruit M.R. On the evaluation of synthetic longitudinal electronic
    health records. BMC Med Res Methodol 2024. doi:10.1186/s12874-024-02304-4
14. Yan C. et al. A Multifaceted benchmarking of synthetic electronic health record generation
    models. Nat Commun 2022. doi:10.1038/s41467-022-35295-1
15. Zamzmi G. et al. Scorecard for synthetic medical data evaluation. Communications Engineering
    2025. doi:10.1038/s44172-025-00450-1
16. Generating synthetic electronic health record data: a methodological scoping review with
    benchmarking on phenotype data and open-source software (SynthEHRella). JAMIA 2025.
    doi:10.1093/jamia/ocaf082
17. Synthetic data generation methods for longitudinal and time series health data: a systematic
    review. BMC Med Inform Decis Mak 2025. doi:10.1186/s12911-025-03326-8
18. Evaluation of temporal preservation in synthetic longitudinal patient data. J Biomed Inform
    2026. doi:10.1016/j.jbi.2026.105074
19. Generation of synthetic clinical text: a systematic review. npj Digit Med 2026.
    doi:10.1038/s41746-026-03438-z
20. SynthMedic: Utilizing large language models for synthetic discharge summary generation,
    correction and validation. J Biomed Inform 2025. doi:10.1016/j.jbi.2025.104906
21. Generation and Evaluation of Realistic Synthetic Clinical Progress Notes for Prostate Cancer
    using Large Language Models. medRxiv 2026. doi:10.64898/2026.05.25.26354027
22. Publicly Shareable Clinical Large Language Model Built on Synthetic Clinical Notes. ACL
    Findings 2024. doi:10.18653/v1/2024.findings-acl.305
23. Towards Automatic Generation of Shareable Synthetic Clinical Notes Using Neural Language
    Models. ClinicalNLP 2019. doi:10.18653/v1/w19-1905
24. Two Directions for Clinical Data Generation with Large Language Models: Data-to-Label and
    Label-to-Data. EMNLP Findings 2023. doi:10.18653/v1/2023.findings-emnlp.474
25. TWIN: Personalized Clinical Trial Digital Twin Generation. KDD 2023. doi:10.1145/3580305.3599534
26. TWIN-GPT: Digital Twins for Clinical Trials via Large Language Model. ACM TOMM 2024.
    doi:10.1145/3674838
27. Digital twins, synthetic patient data, and in-silico trials: can they empower paediatric
    clinical trials? Lancet Digit Health 2025. doi:10.1016/j.landig.2025.01.007
28. Jin Q. et al. Matching patients to clinical trials with large language models (TrialGPT).
    Nat Commun 2024. doi:10.1038/s41467-024-53081-z
29. Gupta S.K. et al. PRISM: Patient Records Interpretation for Semantic clinical trial Matching
    system using large language models. npj Digit Med 2024. doi:10.1038/s41746-024-01274-7
30. Zero-Shot Clinical Trial Patient Matching with LLMs. NEJM AI 2024. doi:10.1056/aics2400360
31. Retrieval-Augmented LLMs for Evidence Localization in Clinical Trial Recruitment from
    Longitudinal EHR Narratives. arXiv:2604.05190 (2026). doi:10.48550/arXiv.2604.05190
32. TIMER: temporal instruction modeling and evaluation for longitudinal clinical records.
    npj Digit Med 2025. doi:10.1038/s41746-025-01965-9
33. MedAgentBench: A Virtual EHR Environment to Benchmark Medical LLM Agents. NEJM AI 2025.
    doi:10.1056/aidbp2500144
34. Agent Hospital: A Simulacrum of Hospital with Evolvable Medical Agents. arXiv:2405.02957
    (2024). doi:10.48550/arXiv.2405.02957
35. AgentClinic: a multimodal benchmark for tool-using clinical AI agents. npj Digit Med 2026.
    doi:10.1038/s41746-026-02674-7
36. Johnson A.E.W. et al. MIMIC-IV, a freely accessible electronic health record dataset.
    Sci Data 2023. doi:10.1038/s41597-022-01899-x；MIMIC-IV-Note（PhysioNet，需资质）
37. Generation and evaluation of synthetic patient data. BMC Med Res Methodol 2020.
    doi:10.1186/s12874-020-00977-1

> 注：部分 2026 年文献为 arXiv/预印本（检索日期 2026-12-22）。引用时请按最终发表版本核对。
