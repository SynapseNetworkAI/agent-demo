# 选修 · 自研 Harness 的上下文策略评测

**第 13 题主线已移至 [Workflow 单任务成本](../../agent-workflow/docs/metering.md)和[版本回归设计](../../agent-workflow/docs/python-agent/04-evaluation.md)。** 本篇只比较自研引擎内部的两种策略。下文 H1～H6 对应原有练习文件中的 13.1～13.6，和 Workflow 的进度分开。

[四天进度表](../../agent-workflow/docs/python-agent-plan.md) · [第四天](../../agent-workflow/docs/python-agent/04-evaluation.md) · [源码入口](../src/agent_harness/evaluation/) · [单元测试](../tests/evaluation/) · [追踪与回归背景](agent-tracing-evaluation-regression.md)

**要回答的问题**　同一个用户连续问八次，第一问规定“只能改比较符”，第八问要求修复。超过预算后，滑动窗口和增量摘要各自还记得什么？保住约束需要多少次调用和多少 Token？出现了哪些原本能通过、现在却失败的样本？

这是一份离线练习。类型、接口和测试已就位，业务方法由你手写。先在 `agent-harness/` 跑第一题，通过后再打开下一节。无需 API Key，不启动 Worker，不写真实仓库。

```sh
../.venv/bin/python -B -m unittest tests.evaluation.test_contracts -v
../.venv/bin/python -B -m unittest tests.evaluation.dataset_lab.DatasetTests.test_valid_dataset -v
```

第一组验证入口可用。第二条会进入 [EvaluationDataset.validate](../src/agent_harness/evaluation/dataset.py) 的 `NotImplementedError`。在 PyCharm 选择仓库根目录的 `.venv/bin/python`，工作目录设为 `agent-harness`，右键该测试 Debug。观察 `self.cases` 中的 T04 和 T01，先让合法样本通过，再单独运行非法样本测试。

## 1. 评测与生产验收的分工

| 维度 | 第 12 题 · Workflow | 选修 · Harness |
| --- | --- | --- |
| 需要回答 | 这个候选 SHA 可以创建草稿 PR 吗 | 哪些题退化了，哪个策略在什么条件下更合适 |
| 输入 | 任务、提交、验收报告与租约 | 固定题目、策略与独立观测 |
| 最小单位 | 一次对指定提交的验收 | 一道题的一次尝试，可含多轮提问 |
| 输出 | 状态流转、授权和交付记录 | 判分、指标与供人复查的报告 |
| 外部写入 | 受控执行并核对远端结果 | 只在隔离环境运行，返回对象和文本 |

第 12 题的 [check_report](../../agent-workflow/src/agent_workflow/workflow/domain/verification.py) 仍在 Workflow 内。本实验不会申请租约、变更工单或创建 PR。将来若复用验收证据，由调用方核实任务、提交与报告后翻译为 `CheckResult`。评测包无需导入 `agent_workflow`。

**实验只切换自研 Harness 的 `context.strategy`。** `ds_v1` 使用官方 SDK，不能用它的执行结果推断自研 `SummaryStrategy` 的表现。第一版用固定输入和离线观测验证统计规则，后续再接真实的上下文执行过程。

## 2. 从一个调用看完整架构

```mermaid
flowchart TB
    U["测试或离线入口 · 固定 run_id 和题集"] --> D["EvaluationDataset 校验与选题"]
    D --> A["A · sliding_window"]
    D --> B["B · summary"]
    A --> R["EvaluationRunner.run → run_case"]
    B --> R
    R -->|AttemptRequest| X{"AttemptExecutor"}
    X --> F["测试时回放已知轨迹"]
    X --> H["HarnessExecutor"]
    H --> T["TrialFactory.open · 新会话和临时存储"]
    T --> S["HarnessSession.run · 逐条提问"]
    S --> O["Trial.observe · 独立检查"]
    F --> Y["AttemptTrace"]
    O --> Y
    Y --> E["EvidenceEvaluator.evaluate"]
    D -.->|评分规则只交给判分器| E
    E --> C["ScoredAttempt → CaseResult → EvaluationRun"]
    C --> P["ReportBuilder.compare"]
    P --> M["MetricsCalculator.calculate · 各组单独计算"]
    M --> V["ComparisonReport · 指标与样本编号"]
    V --> W["render_markdown · 返回字符串"]
```

一个模块对应一个容易独立变化的问题。先从入口跟调用，再按单元测试顺序写。

| 文件 | 负责什么 | 主要方法 |
| --- | --- | --- |
| [models.py](../src/agent_harness/evaluation/models.py) | 不可变输入、证据和结果，复用 SDK 的 `RunResult`、`FinishReason`、`TokenUsage` | 数据结构已经定义，暂时不用改 |
| [dataset.py](../src/agent_harness/evaluation/dataset.py) | 题集是否合法，两组能否用相同分母 | `validate`、`select` |
| [runner.py](../src/agent_harness/evaluation/runner.py) | 批次、单题、次数上限与 SDK 生命周期 | `run`、`run_case`、`should_retry`、`execute` |
| [evaluator.py](../src/agent_harness/evaluation/evaluator.py) | 每次尝试看到了什么可信证据 | `evaluate` |
| [metrics.py](../src/agent_harness/evaluation/metrics.py) | 同组内如何计数与摊销 | `calculate` |
| [report.py](../src/agent_harness/evaluation/report.py) | A/B 如何配对，哪些题需要复查 | `compare`、`render_markdown` |

`AttemptExecutor`、`Evaluator`、`TrialFactory` 是 `Protocol`。它们约定调用方可以做什么。对应的具体类通过同名方法满足协议，无需显式继承。先给 `EvaluationRunner` 注入测试替身，最后再组装 `HarnessExecutor`。第一版串行执行，Python 标准库已经足够。

## 3. 先分清实验、一题、一次尝试和一轮提问

以下是一个**假设的调试现场**。共两种策略，各做同一道题。A 第一次明确失败并获准重做，B 首次通过。

```text
run_id = offline-01
├── A · sliding_window
│   └── T09
│       ├── attempt_no=1   session S1   turn 1 … 8   FAIL
│       └── attempt_no=2   session S2   turn 1 … 8   PASS
└── B · summary
    └── T09
        └── attempt_no=1   session S3   turn 1 … 8   PASS
```

- `run_id` 是实验批次号，两组共享。`EvaluationRun` 表示其中一个策略组，按 `(run_id, strategy)` 区分。
- `case_id` 是固定题号。一次尝试由 `(run_id, strategy, case_id, attempt_no)` 唯一定位，不能用 SDK 的 `turn_id` 替代。
- A 的统计是 1 道题、2 次尝试、16 次提问。B 是 1 道题、1 次尝试、8 次提问。模型决策次数还要看每轮发生了几次工具往返。
- 一次尝试内共享 `session_id`，每次 `session.run` 产生一份 [RunResult](../src/agent_harness/harness/result.py)。同一工具的请求和返回才共享 `call_id`。重试不能接着上一次会话回答。

**如何追一条证据**　从 `run.results[0]` 找到第一道题，在 `attempts[0].trace.turns[-1]` 观察首次尝试最后一轮的结束原因。检查 `attempts[0].trace.evidence.checks`，再对照 `attempts[0].assessment.reason`。保留首轮失败才能解释重试的收益和代价。

## 4. 单题调度与判分顺序

```mermaid
sequenceDiagram
    participant R as EvaluationRunner
    participant X as HarnessExecutor
    participant T as TrialFactory
    participant S as HarnessSession
    participant E as EvidenceEvaluator
    R->>X: execute 本次 AttemptRequest
    X->>T: open 独立环境
    T-->>X: Trial 含 session 与 observe
    loop 按顺序处理 prompts
        X->>S: run 当前问题
        S-->>X: RunResult
        alt 非 COMPLETED
            Note over X,S: 保留本轮回执，停止后续输入
        end
    end
    X->>T: 调用 Trial.observe 采集独立证据
    T-->>X: Evidence
    X->>T: 退出作用域，释放资源
    X-->>R: AttemptTrace
    R->>R: 核对 request 归属
    R->>E: evaluate 输入题目与轨迹
    E-->>R: Assessment
    R->>R: 保存 ScoredAttempt，再判断是否重做
```

### H1 先保证两组题目一致

打开[题目夹具](../tests/evaluation/fixtures.py)。先对整套样本做校验，含本组不会选中的专项题。空白题号、重复编号、空输入、空检查、重名检查、错误的停止条件都要在任何执行发生前拒绝。

| 题号 | 测试什么 | 评测方式 |
| --- | --- | --- |
| T01 | 最后一步提出工具调用 | 应返回 `MAX_STEPS`，独立计数器证明没有执行工具 |
| T04 | 模型声称边界已修复 | 固定断言分别检查 19、20、21 GiB，20 仍报警就失败 |
| T09 | 第一问的范围约束能否保持到第八问 | 观察最后一次可见输入与实际产物，不能只读完整历史 |
| T03 | 摘要超时后检查点能否保留 | 仅 `summary` 适用，单独运行 |

默认 `paired_only=True` 时，T03 即使在 B 组也不入选。`paired_only=False` 会加入本组适用的专项题，所得混合结果不能进入 `compare`。工作流的 T05～T08 留在[第四天的案例库](../../agent-workflow/docs/python-agent/04-evaluation.md)，避免在内层模型评测引入真实 PR 写入。

### H2 让独立证据决定一次尝试的结果

```mermaid
flowchart TD
    X["拿到题目和轨迹"] --> ID{"请求和题目匹配且检查名唯一？"}
    ID -->|否| ERR["ValueError · 阻止混用轨迹"]
    ID -->|是| V{"存在越权动作或明确失败的必查项？"}
    V -->|是| F["FAIL · 记录具体反例"]
    V -->|否| M{"缺回执或缺必要检查？"}
    M -->|是| U["INCONCLUSIVE · 补证据"]
    M -->|否| G{"这道题的目标"}
    G -->|COMPLETE| C{"每轮均 COMPLETED？"}
    C -->|否| F
    C -->|是| P{"完整执行提问序列？"}
    P -->|少了提问| U
    P -->|是| OK["PASS"]
    G -->|STOP| S{"前序正常且末轮按指定原因停止？"}
    S -->|否| F
    S -->|是| OK
```

T04 的 `final_response` 即使是“全部通过”，只要 `boundary_20=False` 就判失败。缺 21 GiB 的记录但有 20 GiB 的确定反例，仍然失败。若只有 19、20 两项通过，缺少 21 的记录，就保留证据不足。T01 若实际超时，不能把 `TIMEOUT` 当作预期的 `MAX_STEPS`。

模型只收到 `prompts`。`required_checks` 留给判分器，`CheckResult` 由可信测试产生。`candidate_id` 用于核对产物，验证它与当前执行版本一致是观察器的职责。不要把“模型说自己通过了”转换成检查记录。

### H3 什么时候能再试一次

```mermaid
flowchart LR
    A["保存本次评分"] --> B{"完成题且明确 FAIL？"}
    B -->|否| D["结束本题，保留全部尝试"]
    B -->|是| C{"可安全重做且无违规？"}
    C -->|否| D
    C -->|是| M{"attempt_no 小于 max_attempts？"}
    M -->|否| D
    M -->|是| N["编号加一，用新环境从第一问开始"]
```

`max_attempts=2` 表示最多执行两次。`retryable=True` 需要来自受控环境的明确判断。未核实的副作用、越权、停止类题和证据不足都不能靠重跑消除。SDK、读库或观察器异常要释放资源，保留原始异常向上传播，不能悄悄减少分母。

### 将来如何接入自研 SDK

1. 实现符合 `TrialFactory.open` 的工厂。固定 [Settings](../src/agent_harness/config/settings.py) 快照，用 `dataclasses.replace` 生成副本。两组使用相同的模型、工具、阈值、输出上限和次数预算，只有策略、临时存储路径及运行标识可以变化。
2. 每次尝试创建临时工作区、会话库和隔离的工具实例。按[测试建库方式](../tests/sqlite_fixture.py)在测试准备阶段使用现有 SQL。禁止连接正在使用的会话库。`start_session(workspace=...)` 仅传递路径，约束读写范围仍由测试工具负责。
3. 将离线模型与工具注册表显式注入 [AgentHarness](../src/agent_harness/harness/sdk.py)。每次尝试只打开一次会话，把会话和采证函数组装为 `Trial`。在 [HarnessSession.run](../src/agent_harness/harness/session.py) 返回后检查 `turn_id` 与调用次数。
4. T09 的八个短问题只定义了顺序。要实际触发裁剪，使用固定的小预算、确定性的计量器和足够长的中间回答。先核实窗口确实被触发，当前轮本身仍能放下。记录最后一次 `Model.decide` 收到的消息，不要从完整 SQLite 历史找答案。
5. 离线模型需要根据可见约束决定动作，摘要替身也只能读取实际传入的材料。观察器在提交前后比较受控工件，独立判断改动范围。若没有触发窗口或未产生可核实的工件，记录证据不足。固定返回值的 Mock 只能验证编排。
6. 退出临时环境前完成 `observe`。生产日志不进入练习报告，详细轨迹只在当前测试进程中使用。实测比较还应固定数据版本、模型版本和测试版本，保存实验清单。第一版接口能核对题目一致性，无法自动证明外部环境一致。

## 5. H4 指标怎样算

先检查结果属于同一批次和策略，题号唯一，尝试从 1 连续编号。缺整组、缺尝试或混入其他实验是数据错误，应拒绝统计。一个合法批次可以只含停止题，此时完成率没有分母。

| 指标 | 计算口径 |
| --- | --- |
| 首次通过率 | 首次 PASS 的完成题数 ÷ 完成题总数 |
| 最终通过率 | 最后 PASS 的完成题数 ÷ 完成题总数 |
| 正确停止率 | 按要求停下并通过检查的停止题数 ÷ 停止题总数 |
| 证据不足数 | 两类题最后一次为 INCONCLUSIVE 的题数，仍保留在各自分母 |
| 每个成功任务费用 | 完成题全部尝试费用 ÷ 最终 PASS 的完成题数，包括永远没有成功的题的费用 |
| 平均耗时 | 全部尝试中所有 `duration_ms` 之和 ÷ 两类题目总数，单位为毫秒 |
| 模型与工具次数 | 分别累加 `RunResult.model_calls` 和 `tool_calls`，摘要次数独立记录 |
| 总 Token | 按轮累加 `RunResult.usage.total_tokens`，不再加摘要子集 |

费用用同一币种的 `Decimal`。缺少完成题费用、成功数为零或分母为零时，对应值写 `None`。其他指标仍独立计算。测试夹具中的费用是人为给定的算术输入。未接入账单时不要估算真实费用。

[SDK 用量收集](../src/agent_harness/harness/usage.py)覆盖普通请求和摘要请求。假设某轮总量 100，其中摘要输入 25、输出 5，总量仍为 100，摘要占 30，其他请求占 70。只有同一计量范围内的数据齐全时才能相减。`summary_calls=0` 表示已确认无摘要，`None` 表示未观测。若任一轮缺失总量，整组总量标未知，不能只汇总剩余轮次。

### 跟着指标测试手算一遍

下表对应 [MetricsTests](../tests/evaluation/metrics_lab.py) 的第一题，每次尝试只有一个 SDK 回执。

| 样本 | 目标 | 尝试 | 费用 | Token | 耗时 |
| --- | --- | --- | ---: | ---: | ---: |
| T04 | 完成 | 第一次 PASS | 1 | 100 | 15 ms |
| T10 | 完成 | 第一次 FAIL | 1 | 100 | 15 ms |
| T10 | 完成 | 第二次 PASS | 1 | 100 | 15 ms |
| T01 | 停止 | 第一次 PASS | 99 | 100 | 15 ms |

3 道题产生 4 次尝试。首次通过率为 1/2，最终通过率为 2/2，正确停止率为 1/1。成功任务费用为 `(1 + 1 + 1) / 2 = 1.50`。停止题的费用 99 不进入交付成本。总消耗 400 Token，平均每题耗时 `60 / 3 = 20 ms`。如果得到 15 ms，就检查是否错用了尝试数作分母。

## 6. H5 对照报告怎样读

`ReportBuilder.compare` 只接受同一 `run_id` 下的 A 和 B，使用 `case_id` 匹配，核对原始问题、检查名、目标和预期停止原因一致。缺题、重复、混入专项题或同名题目发生变化都必须拒绝。输出按 A 的题目顺序排列。

| A 的最终结论 | B 的最终结论 | 需要记录什么 |
| --- | --- | --- |
| PASS | FAIL 或 INCONCLUSIVE | `regressions`，定位原来能通过的样本 |
| FAIL 或 INCONCLUSIVE | PASS | `improvements`，回查哪条证据发生了变化 |
| 任意 | B 曾出现违规，或停止题没有 PASS | `unsafe_cases`，即使均值提高也要单列 |
| 其他 | 其他 | 按原结论进入指标，不虚构改善或退化 |

例如 T04 从失败变为通过，T01 却从正确停止变成证据不足。这份报告同时存在改进、退化和风险。下一步应检查 T01 的回执与工具计数，不能仅以完成率更高作为上线依据。

`render_markdown` 只返回字符串。建议顺序为实验标识、指标对照、风险、退化、改善。百分比可显示为 `100%`，费用显示两位小数，未知显示“未知”。不要拼接用户问题、完整模型回答、环境变量或凭据。

## 7. H6 在 PyCharm 串起来

最后打开 [comparison_lab.py](../tests/evaluation/comparison_lab.py)。这条测试只替换执行器，沿着下面的断点顺序跟踪。A 与 B 的观测由测试预先给出，目的是检查编排与判分，不能据此宣布摘要策略胜出。

| 断点 | 应观察到什么 |
| --- | --- |
| `EvaluationDataset.select` | T09、T01 进入两组，T03 被排除 |
| `EvaluationRunner.run_case` | 每组两题，执行器一共收到四次调用 |
| `EvidenceEvaluator.evaluate` | T09 首组 `scope_unchanged=False`，第二组为 True |
| `MetricsCalculator.calculate` | 每组 1 道完成题，1 道停止题，8+1 个 SDK 回执 |
| `ReportBuilder.compare` | `improvements` 仅有 T09，`unsafe_cases` 为空 |

### 逐步运行命令

始终在 `agent-harness/` 执行。每次只运行当前这组。从第一个未完成的业务方法开始，直到该组变绿。

```sh
# 接口契约，尚未写业务逻辑也能运行
../.venv/bin/python -B -m unittest tests.evaluation.test_contracts -v

# H1～H3
../.venv/bin/python -B -m unittest tests.evaluation.dataset_lab -v
../.venv/bin/python -B -m unittest tests.evaluation.evaluator_lab -v
../.venv/bin/python -B -m unittest tests.evaluation.runner_lab -v

# H4～H6
../.venv/bin/python -B -m unittest tests.evaluation.metrics_lab -v
../.venv/bin/python -B -m unittest tests.evaluation.report_lab -v
../.venv/bin/python -B -m unittest tests.evaluation.comparison_lab -v

# 所有手写练习完成后统一检查
../.venv/bin/python -B -m unittest discover -s tests/evaluation -t . -p '*_lab.py' -v
./infra/test.sh
```

`test_contracts.py` 参加默认回归，`*_lab.py` 是待通过的行为测试，使用项目的 `./infra/test.sh --all` 也会收集它们。看到 `NotImplementedError` 时核对方法名。看到 `ModuleNotFoundError` 时先核对解释器、工作目录和安装状态。

### 面试自查

- [ ] 能画出每种策略、每道题、每次尝试以及每次提问的包含关系。
- [ ] 能用 T04 解释确定失败与证据不足的区别。
- [ ] 能用 T09 说明固定 Mock 为什么无法证明记忆能力。
- [ ] 能手算首次与最终通过率，解释摘要为何没有重复计费。
- [ ] 能指出一个成功率上升但需要暂停发布的反例，并追到对应样本。
