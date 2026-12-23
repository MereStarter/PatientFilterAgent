# R1 全病历单次推理与 Agent 配对实验

[课程报告](../../report.md) · [分层结果](original_106/summary.csv) · [配对差值](original_106/paired_deltas.csv) · [逐例裁决](original_106/paired.csv) · [用量](original_106/usage.json)

本次测试限定为同一批 106 名 Synthea 合成患者的五种病历条件，每人核验七份协议。四个 Agent 臂复用冻结结果，单次推理 L 在查看冻结结果之后追加。S 是固定文本规则补充。结果仅说明已知模板上的表现。

## 离线复核

在当前仓库根目录用 Python 3.12 执行。无需模型凭据或数据库。请保留 Python 的断言检查。命令会在 results/tmp 中创建缓存，并按原名重写 original_106 中的五份统计文件。若已有改动，先使用干净的工作副本。

```shell
python scripts/run_one_shot_r1.py prepare
python scripts/test_one_shot_r1.py
python scripts/score_one_shot_r1.py original 106
```

输入来自 [病历归档](../../data/event_gate_v3/README.md) 与 [R1 协议](../../protocols_realistic)。核对清单后应显示 3,710 个组合、3,248 份唯一请求，重度转抄和拆分组 66 人的全部输入相同，复用 462 份回答。每组均有 742 个组合。公开版适配了压缩存储、跨平台换行与本轮五种条件的读取，离线重算输出已与实验归档逐字节核对。此前的冻结清单和设计文件保留原始摘要，发布范围由 [本次选择清单](original_106.json) 确定。

- [原始返回](raw.jsonl.gz) 按一行一条请求保存，使用 corpus 和 protocol_id 定位，含模型原文、文书编号、输入摘要、耗时与用量。患者身份均为合成标识。对应的系统提示、模型参数、输入摘要和协议版本见 [设计文件](design.json)。[调用记录](requests.jsonl) 仅含请求元数据。开发试跑 3 次单列于 pilot，不计入正式结果。
- [当次调用源码快照](provenance/run_one_shot_r1.py.txt) 对应选择清单的 code 摘要，供审计。公开版 [输入脚本](../../scripts/run_one_shot_r1.py) 复原全文并逐病例核验，文书编号按 corpus 函数的顺序从 1 开始。评分阶段复算请求摘要，不向模型提供金标准或冻结计划。
- [冻结结果](../five_arm_holdout) 按 clean、v1、light、heavy、split 分组，依次为基础、基础冲突、轻度转抄、重度转抄、重度转抄并拆分报告。各组 outputs.jsonl.gz 含逐条证据、裁决和执行轨迹。评分使用[基础金标准](../../data/p1_realistic/test_truth.json)和[冲突金标准](../p1_conflict_v1/test/ground_truth.json)。用于标注的完整记录不进入筛查。
- [单次推理明细](original_106/one_shot_details.csv) 检查条款状态、引用编号与总裁决的一致性，不修正模型原判。引用存在性不能证明内容支持结论。无效输出计错，单独报告，不算复核。
- 分层表中 P1 和 hard 分别指常规和困难协议。无依据裁决率分母为证据不足的组合，错排除率分母为完整病历下合格的组合。准确率和复核率以全部组合为分母。配对差值按前者减后者，每一条件内按患者重采样 5,000 次，种子 20261229。

## 调用记录与费用

实验时调用 qwen3.8-flash，温度 0，关闭思考，不截断输入。按照[北京区公开价格](https://help.aliyun.com/zh/model-studio/qwen3-8-flash)，非缓存输入、缓存输入和输出每百万 Token 分别为 0.8、0.1 和 2.7 元。正式请求估算 22.35 元，以账单为准。

批处理脚本仅供另行授权的付费重复实验。检测到已发布的返回归档时会停止。重复实验须在独立副本中另设结果目录并重新锁定调用脚本和选择清单，使用本地环境变量或 PFA_ENV 指向配置文件。不要将 API 密钥提交到仓库。模型别名、缓存和服务端状态可能变化。