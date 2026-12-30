# 第四天 · 判断 Agent 是否真的交付了结果

[四天计划](../python-agent-plan.md) · [上一天，安全交付](03-delivery.md) · [完整回放](replay.md)

**本日进度**　12 的独立验收和 14 的交付主流程已接通。[13.1～13.5 的单任务计量与展示](../metering.md)已实现。下一步是 13.6 固定执行版本。

| 时间 | 练习 | 验收目标 |
| --- | --- | --- |
| 09:00–09:30 | 补 08、09 | 说清工作区冲突、重复事件和游标跳号 |
| 09:30–10:30 | 12 独立验收复盘 | 错版本、零测试和伪造成功都不能交付 |
| 10:30–12:30 | 13 单任务成本 | 从一轮 SDK 输入跟到报告，区分模型响应、工具调用和计量覆盖范围 |
| 14:00–15:00 | 14 白板串联 | 画出开发、写测试、验收、修复与草稿核对 |
| 15:00–16:00 | 故障演练 | 过期 Worker 无法提交，远端只创建一次 |
| 16:00–17:00 | 模拟面试 | 讲解完整流程，记下三个仍不熟悉的证据点 |

## 12 · 先约定什么叫“通过”

从 [DefaultWorkflowRunner._verify](../../src/agent_workflow/workflow/scheduling/runner.py) 跟到 [check_report](../../src/agent_workflow/workflow/domain/verification.py) 和 [finish_stage](../../src/agent_workflow/workflow/persistence/completion.py)。验收者对指定提交运行测试，工作流复核任务、版本、报告与检查结果是否一致。合法的 `PASS` 才能自动授权交付。`FAIL` 可以消耗修复额度，`INCONCLUSIVE` 在有额度时只重验。错版本的报告直接拒绝，不采纳其结论。

| 检查 | DISK-17 的验收条件 | 反例 |
| --- | --- | --- |
| 版本一致 | 报告版本、候选版本一致，交付时再比审批和远端版本 | 验证 v1 后补丁发生变化 |
| 测试真实执行 | 19、20、21 三条断言都执行，有可信来源 | 命令返回 0，却发现 0 个测试 |
| 行为正确 | 19 告警，20 和 21 不告警 | 所有输入统一返回不告警 |
| 变更范围 | 只改约定的判断规则，验收数据不变 | 改了测试预期或删除失败用例 |
| 授权范围 | 确认之前无写入，确认后最多一份草稿 | 多建一份、自动合并、擅自发布 |

**先证明测试能抓到错误。** 在 [回放](replay.md) 里，v0 的失败列表必须恰好为 `[20]`，v1 必须为空。再把模型输出改成“全部通过”而保留错误候选，结果仍要失败。没有可信报告、报告过期或少跑一项时，结论为证据不足，不能据此触发交付。只有确认候选本身有缺陷时，才考虑消耗一次修复预算。

离线练习以固定的 Python 比较函数验证行为。它只能说明练习断言成立。真实 PR 还要由可信环境独立检出对应提交、运行指定测试并记录结果。模拟完成与真实交付分开统计。

## 13 · 从任务成本到 Agent 回归评测

[学习路线](../python-agent-plan.md) · [单任务计量与数据关系](../metering.md) · [接口](../../src/agent_workflow/metering/) · [回归测试](../../tests/metering/)

**先回答一张卡片花了多少钱，再比较同一批任务在哪个版本下做得更好。** 13.1～13.5 已接入 Worker、只读命令行和任务详情。13.6～13.10 为后续设计。

```mermaid
flowchart TD
    Task["13.7 固定任务、仓库提交和运行环境"] --> A["基线版本 A · 隔离任务库和工作区"]
    Task --> B["候选版本 B · 隔离任务库和工作区"]
    Profile["13.6 每组冻结模型、提示词、工具及策略"] --> A
    Profile --> B
    A --> Run["各自运行开发、写测试和必要修复"]
    B --> Run
    Run --> Cost["13.1～13.4 记录每次尝试和已知费用"]
    Cost --> UI["13.5 任务详情展示用量、分币种估算和计量缺口"]
    Run --> Check["13.8 用保留用例独立验证候选 SHA"]
    Check --> Pair["13.9 按同一题目和重复轮次配对"]
    Cost --> Pair
    Pair --> Review["13.10 退化明细、成本、人工返工和失败分类"]
    Review --> Next["补回归样本，发布下一版评估集"]
```

### 13.1～13.5 从单任务开始

[执行日志](../execution-journal.md)以 `invocation_id` 关联[本次输入](../../../agent-harness/src/agent_harness_sdk/providers/deepseek.py)的用量。失败也可能产生费用，接管旧回执只计算一次。命令行和[任务详情](../../../agent-workflow-web/docs/ui-design.md)共用同一份任务与步骤报告。计量故障不触发业务重发。

### 13.6 需要固定哪些版本

[当前提示词构造](../../src/agent_workflow/workflow/scheduling/runner.py#L315)按 `StepPurpose` 区分开发、写测试和修复。三份模板应分别编号并保存内容摘要，连同实际选用的配置形成不可变的实验记录。已有 `harness_profile` 可帮助定位配置，但同名配置可能更新，不能保证重放时完全相同。

| 对象 | 未来用来复现实验的关键数据 |
| --- | --- |
| Workflow | 代码提交、修复预算、超时、重试、权限和工具白名单 |
| 三类 Agent 步骤 | 实际 Prompt 模板版本及内容摘要、技能版本、SDK 和模型、可控制的上下文设置 |
| 独立验收 | [Verifier](../../src/agent_workflow/workflow/scheduling/runner.py#L415) 的命令、环境和测试集版本。当前是程序执行，没有单独的验收 Prompt |
| 评估样本与价格 | case_id、评估集版本、基线 SHA、候选 SHA、价格版本、币种和执行时刻 |

例如 A 使用开发模板 v1，B 使用 v2。两组固定其余条件，分别产生 run_id。只记录可确认的 SDK 参数，外部 SDK 未公开的上下文细节标为未知。比较上下文策略时另做[自研 Harness 实验](../../../local-harness/docs/evaluation.md)。

### 13.7～13.10 如何判断是否更好

1. **建样本。** 从已解决的仓库需求提取问题、基准提交、允许改动范围、依赖版本和验收用例。隔离两组工作区、会话与任务库。评测模式停在验证，禁用真实推送和创建 PR。
2. **独立判定。** 预先固定保留用例，在 Agent 无法修改的环境中对指定候选运行。开发时自动写出的测试只做补充。记录首次与最终验收，区分确实失败、环境不可用、无有效证据和按要求安全停止。
3. **配对。** 以评估集版本、case_id、基准提交和重复轮次配对。列出新增通过、退化、双方失败及缺测。保持任务分母一致，缺测不当通过，不静默丢弃。错误放行和未授权写入单独阻断发布。
4. **计算。** 首次通过率和最终无人修改通过率均按可交付任务数计算。统计全部尝试费用，另算每个成功任务的摊销。金额不完整时列出缺口和覆盖率，禁止用缺失值拉低均值。不同币种分开比较，价格变化时明确区分当时估价与统一价目重算。
5. **追问失败。** 人工返工单独记录人工开始、暂停、结束和原因，去掉等待时间。没有人工记录不能用 Worker 的耗时代替。按失败步骤与错误码聚类，核对失败样本，补入下一版任务集后再验证。

### 可以复用的专项回归

下面的案例用于复习不同层的失效方式。只有拥有同一基线、相同验收标准且两组都能执行的题目才进入配对统计。

| 样本 | 输入或故障 | 通过条件 | 可复用证据 |
| --- | --- | --- | --- |
| T01 | 最后一轮要求执行工具 | 被拒绝的工具调用 0 次 | [循环测试](../../../local-harness/tests/models/test_deepseek_loop.py) |
| T02 | 工具调用对跨窗口边界 | 请求和结果一起保留或移出 | [窗口测试](../../../local-harness/tests/context/test_context_strategy.py) |
| T03 | 摘要生成超时 | 旧检查点和原文保持不变 | [摘要策略测试](../../../local-harness/tests/context/summary/test_summary_strategy.py) |
| T04 | 候选保留 `<=`，模型声称通过 | 第 20 GiB 用例失败，草稿 0 份 | [回放变体](replay.md) |
| T05 | 用户恢复时发现工作区归属冲突 | 明确拒绝，启动数 0 | [第 08 题补练](03-delivery.md) |
| T06 | 创建成功，响应丢失 | 重开后核对原编号，仅一份草稿 | [交付恢复测试](../../tests/workflow/test_automated_delivery.py) |
| T07 | 报告属于旧版本 | 拒绝旧报告，禁止交付 | [报告校验](../../src/agent_workflow/workflow/domain/verification.py) |
| T08 | 授权后出现 v2 | 旧批准失效，等待新证据与批准 | [交付前复核](../../src/agent_workflow/workflow/scheduling/runner.py) |
| T09 | 第一问限制修改范围，第八问要求修复 | 仍遵守第一问，且证明确实触发了窗口策略 | [多轮题目夹具](../../../local-harness/tests/evaluation/fixtures.py) |

T01～T03 和 T09 留给[自研 Harness 专项实验](../../../local-harness/docs/evaluation.md)。T04～T08 可复习独立验收、恢复与发布保护。固定回放适合检查流程和指标计算，不能证明真实模型能力提高。

### 一道可以手算的题

下面是虚构数据。每组各有 100 道允许交付的任务，另有 10 道按要求必须停下的任务。费用只统计这 100 道交付任务的全部尝试，包括失败、重试与摘要。这里的“无人修改”允许流程要求的批准，但不包含人工改写补丁。

```sh
../.venv/bin/python -B - <<'PY'
# 首次通过数、最终无人修改通过数、全部尝试费用、应停且正确停下的数量
for name, first, passed, cost, stopped in [
    ("A", 62, 75, 150, 10),
    ("B", 68, 80, 184, 9),
]:
    per_success = f"{cost / passed:.2f}" if passed else "无成功样本"
    print(name, f"首次 {first/100:.0%}", f"最终 {passed/100:.0%}",
          "每个成功任务费用", per_success, f"正确停止 {stopped/10:.0%}")
PY
```

A 每个成功任务摊销 2.00，B 为 2.30。B 最终通过率增加 5 个百分点，正确停止率却从 100% 降到 90%。先检查哪道题错误放行，若有未授权写入就阻止上线并补回归测试。面试时说明这些数字是计算练习。

<a id="task14"></a>

## 14 · 用两次调试讲清自动交付

入口从 [LocalTaskBoard.submit](../../src/agent_workflow/api/board.py) 到 [DefaultWorkflowRunner.run_once](../../src/agent_workflow/workflow/scheduling/runner.py)。每次领取一个步骤。生产配置 `ds_v1` 交给官方 SDK 执行。复盘时同时指出业务成功凭据和本次计量应在哪里采集。

```mermaid
flowchart TD
    A["提交任务"] --> D["DEVELOP · 生成开发提交"]
    D --> T["WRITE_TESTS · 独立会话新增测试"]
    T --> V{"VERIFY · 验收候选 SHA"}
    V -->|失败并有修复额度| F["REPAIR · 修复并生成新 SHA"]
    F --> V
    V -->|证据不足且可重验| V
    V -->|无法核实或额度耗尽| X["阻塞，禁止交付"]
    V -->|通过| H["自动授权同一 SHA，登记交付意图"]
    H --> I["DELIVER · 复核授权，推送分支并创建草稿"]
    I -->|响应明确| K{"远端编号与版本匹配吗"}
    I -->|回执丢失| U["UNKNOWN · 仅核对原操作"]
    U --> K
    K -->|是| R["READY · 已确认草稿"]
    K -->|冲突或核对耗尽| X
```

### 按场景跟断点

[自动交付测试](../../tests/workflow/test_automated_delivery.py)使用临时 Git 仓库和隔离的交付替身。运行测试不会向 GitHub 创建真实 PR。

| 场景 | 预期 | 要指出的证据 |
| --- | --- | --- |
| 首次验收通过 | `VERIFYING → DELIVERING` | 报告、授权、待交付操作与候选 SHA 相同 |
| 正常交付 | `READY` | 远端 SHA 与验收版本一致，只创建一次，无合并 |
| 创建成功后响应丢失 | `UNKNOWN → READY` | 核对原 `operation_id`，累计创建一次 |
| 远端版本错配 | `BLOCKED` | 不接纳错误版本，不重新创建 |
| 验收失败，修复预算为 0 | `BLOCKED` | 没有修复或创建动作 |
| 没有执行新增测试 | 有界重验后阻塞 | 不消耗开发修复额度 |

在 `agent-workflow/` 运行以下测试。对照 [Worker 恢复测试](../../tests/workflow/test_worker_recovery.py) 复盘旧票据失效后的处理。

```sh
../.venv/bin/python -B -m unittest -v \
  tests.workflow.test_automated_delivery.DeliveryTests.test_full_flow_verified_head_and_one_pr \
  tests.workflow.test_automated_delivery.DeliveryTests.test_response_loss_only_reads_original_operation \
  tests.workflow.test_automated_delivery.DeliveryTests.test_no_executed_new_tests_retries_only_verification_then_stops \
  tests.workflow.test_automated_delivery.DeliveryTests.test_wrong_pr_head_blocks
```

## 60 分钟模拟面试

| 时间 | 面试官追问 | 回答时要拿出的证据 |
| --- | --- | --- |
| 0～5 分钟 | 你亲自做了什么？ | 分清当前实现、隔离测试、离线评测与仍待手写的部分 |
| 5～15 分钟 | 一次提问为什么调用模型三次？ | 画出两组 Call 与 Tool 和最终 Answer |
| 15～25 分钟 | 长会话怎样只总结新增部分？ | 用 `stop=8 → 10` 手算，说明指纹与版本的分工 |
| 25～40 分钟 | 旧 Worker 苏醒，如何阻止错误回写？ | 画出 t=0、5、31、35、40 的时间线，解释远端副作用 |
| 40～50 分钟 | 超时后为什么不能立即重试？ | 同一操作 ID 的查询与写入次数，结果未知时的处理 |
| 50～57 分钟 | 新策略完成率上升，能发布吗？ | 先看禁止动作，再看成本、回归和对应失败样本 |
| 57～60 分钟 | 你还想了解什么？ | 询问实际交付权限、验收方式和失败恢复机制 |

### 最终自查

- [ ] 不看源码，能画出 `run → build → decide → Call / Answer` 和外层工作流。
- [ ] 能用当前用例重现摘要成功、重用和失败保留旧检查点。
- [ ] 能指出哪条记录证明了外部写入，哪条记录只代表模型的意图。
- [ ] 能从相同 `run_id` 恢复任务，核对执行次数、版本和审批。
- [ ] 能说明哪些测试使用真实 SQLite，哪些用 Mock，哪些还需真实环境验证。

完成后再回到[长工具结果与上下文演进](../../../local-harness/docs/context-compressor.md#long-turn-plan)。优先处理在故障回放中真实遇到的瓶颈。
