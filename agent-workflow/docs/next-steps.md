# 第 13 题 · 从计量报告到看板展示

[运行说明](../README.md) · [完整进度](python-agent-plan.md) · [成本架构与流程图](metering.md) · [DeepSeek 回执](deepseek-usage.md)

## 已完成 13.1～13.5

Worker 已对接两种 SDK。一次调用的计量范围保存在 `workflow_agent_turns`，明细保存在 `workflow_model_calls`。`UsageBatch` 是写入方法的参数，报告也可从查询结果还原该对象。

```sh
cd agent-workflow
../.venv/bin/python -B -m agent_workflow.metering 2
../.venv/bin/python -B -m unittest discover -s tests/metering -t . -p '*.py' -v
```

查询时将 2 换成目标任务号。用 `usage_status` 检查采集，用 `pricing_status` 检查已知记录的计价情况，再看各币种金额。已配置 DeepSeek 官方分时价。复盘 [AG-4 历史补价](metering.md#reprice)，解释为什么用量采集一直为 2 / 2，计价从 0 / 28 变为 28 / 28。

打开[任务详情](../../agent-workflow-web/docs/ui-design.md)展开「费用明细」，用相同任务号对照命令行。两者复用 [TaskCostReporter.for_task](../src/agent_workflow/metering/report.py)。[只读接口测试](../tests/api/test_task_cost.py)覆盖归属校验、重复上报、失败后重试和分币种金额。

## 下一步 13.6

从开发、写测试和修复的提示词开始，记录每次执行实际采用的模板版本和内容摘要。再把模型、SDK、技能、验收器和执行策略纳入[版本快照](python-agent/04-evaluation.md)，让后续同题回归能够解释费用或通过率变化的原因。

## 已接通的 Workflow 复习入口

已验证 [AG-3 原候选重验](reverification.md)。对比 `verify-1` 与 `verify-2` 的报告，说明为什么模型调用数不变、验收结果却改变，再思考第 13.6 题为什么要记录验收器版本。

以下命令从仓库根目录执行。先预测会发生几次模型调用和几次 PR 写入，再运行测试。

```sh
(cd agent-workflow && ../.venv/bin/python -B -m unittest tests.workflow.test_worker_recovery tests.workflow.test_harness -v)
(cd agent-workflow && ../.venv/bin/python -B -m unittest tests.workflow.test_automated_delivery -v)
```

在 `_recover_or_execute` 看接管后的执行记录，在 `finish_stage` 看修复预算，在 `_deliver` 看回执丢失后如何防止重复创建。工作区与独立测试的设计见[自动交付](automated-development.md)。

### 对照 latest 观察已经接通的执行器

1. 从仓库根目录运行 `(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_health tests.workflow.test_harness -v)`。测试不访问真实模型。在 [worker.main](../src/agent_workflow/workflow/worker.py) 看 `initialize`，在 `_claim_one` 看 `health.ensure_ready`。说明为什么健康检查失败时不会新增 `workflow_agent_turns`。
2. 需要检查本机配置时，运行 `(cd agent-workflow && ./infra/start.sh worker --profile ds_v1 --check)`。它用当前环境的凭据访问模型列表，不提交任务。对照[检查流程图](workflow-harness.md#health)，说出这个检查无法保证什么。
3. 在 [DeepSeek 适配器](../../agent-harness/src/agent_harness_sdk/providers/deepseek.py) 观察首次启动的 `DSH_PERMISSION_MODE` 和恢复时的 `permission_mode`，再检查 `check_before_input` 与唯一一次 `session.run(prompt)` 的先后顺序。比较领取前认证失败和 `begin` 后推理失败各能读到哪些日志。

4. 运行 `(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_worker_outcomes -v)`。在[调度结果与异常](workflow-worker.md#outcomes)的表格中找到空队列、查到候选后缺少密钥和失租三条路径。随后运行 `tests.workflow.test_harness.ExecutorTests.test_terminal_error_is_paused_without_exposing_raw_diagnostics`，对比调度结果 `PAUSED`、步骤 `FAILED` 和尝试 `UNKNOWN` 为什么可以同时出现。

### 第 06 题的七个练习步骤

| 顺序 | 打开哪里 | 练完应能解释什么 |
| ---: | --- | --- |
| 1 | [latest](execution-journal.md#latest) | 为什么第 4 代接管可能只读到 `attempt_no=2`、`epoch=3` |
| 2 | [DeepSeek 事件回放](execution-journal.md#harness-replay) | 503、429 重试成功后为何只有一条日志，401 在什么情况下可以[人工重试](execution-journal.md#manual-retry)，何时必须保留 `UNKNOWN` |
| 3 | [AttemptFailure](execution-journal.md#failure-evidence) | 如何区分提供方的 `AUTH` 和工作流的 `SDK_REJECTED`，如何携带调用编号 |
| 4 | [record_failure](execution-journal.md#failure-transaction) | 如何用最终票据写入一次失败，先完成未知暂停、永久阻塞、重复提交保护和回滚 |
| 5 | [RecoveryManager.decide](execution-journal.md#decisions) | 为什么已成功但未提交的结果要核实采纳，外部结果不明时要暂停 |
| 6 | [RetryPolicy.next_retry_at](execution-journal.md#retry-clock) | 为什么第 4 步安排重试要向上取整到秒，次数耗尽时为何返回 `None` |
| 7 | [重新领取](execution-journal.md#retry-queue)与[采纳旧结果](execution-journal.md#adoption) | 沿 `run_once` 调试到期重领与回执采纳。失租或已采纳时均不重发 |

下面第 1～3 步用来复习现有调用链。需要检查租约时，另看[心跳时序图](workflow-recovery.md#heartbeat)。第 4 步是整个项目后续的学习路线。

## 第 1 步，观察 SDK 怎样返回一轮结果

```sh
(cd local-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab -v)
```

在 [engine.run](../../local-harness/src/agent_harness/engine.py) 和 [HarnessSession.run](../../local-harness/src/agent_harness/harness/session.py) 打断点。观察 `EngineResult.turn_id` 与本轮四条消息一致，`model_calls=2`、`tool_calls=1`。校验轮次并退出保存上下文后，SDK 才返回成功。

## 第 2 步，观察工单怎样绑定 SDK 会话

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.executor_lab -v)
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.runtime_lab -v)
```

在 [begin 和 complete](../src/agent_workflow/workflow/persistence/turn_store.py) 分别停下。第一轮发送前只有日志里的 `sdk_session_id`，确认结果后任务上才有 `external_session_id`。恢复时沿用这个值，不能传 `run.session_id`。对照[完整时序图](workflow-harness.md)观察两次执行。测试使用隔离的临时库和本机回放服务。

```mermaid
flowchart TD
    Boot[初始化执行器，查找候选] -->|有候选| Gate{模型预检通过或允许跳过吗}
    Boot -->|空队列| Idle[IDLE]
    Gate -->|否| Error[抛出 ExecutorUnavailableError，未产生尝试]
    Gate -->|是| Claim{竞争领取}
    Claim -->|失败| Conflict[CLAIM_CONFLICT]
    Claim -->|成功| A[核对身份和执行权]
    A -->|凭据失效| LOST
    A -->|数据缺失| Fault[抛出 WorkflowDataError]
    A -->|有效| P{启动心跳并核对执行记录}
    P -->|首次或允许重试| Init[官方 SDK 子进程设置 DSH_PERMISSION_MODE]
    Init --> B{任务已绑定 SDK 会话吗}
    P -->|证据不足| H[准备暂停]
    P -->|已核实旧产物| Adopt{停止心跳后 adopt 成功吗}
    Adopt -->|是| K
    Adopt -->|否| LOST
    P -->|重试额度耗尽| J
    B -->|否| C[start_session]
    B -->|是| D[resume_session 显式传入权限]
    C --> E[登记 STARTED]
    D --> E
    E --> Lease{发送前仍持有租约吗}
    Lease -->|否| LOST
    Lease -->|是| F[执行一次 session.run]
    F -->|成功| G[核对候选，确认回执与绑定，停止心跳]
    F -->|首步拒绝| Reject[停止心跳后记录 FAILED，工单阻塞]
    Reject -->|有预算且确认重试| Queue[原步骤排队，强制预检模型 ID]
    Queue --> Boot
    F -->|结果不确定| Fail[停止心跳后提交 UNKNOWN]
    Fail -->|成功| PAUSE
    Fail -->|失效| LOST
    H --> T{finish 复核票据}
    T -->|有效| PAUSE[记录 STEP_PAUSED，返回 PAUSED]
    T -->|失效| LOST[返回 LEASE_LOST，不能改业务状态]
    G --> I{有本步的有效提交吗}
    I -->|无| J[finish 提交 EXECUTION_BLOCKED]
    I -->|有| K[finish 提交 PATCH_READY]
    J -->|有效| BLOCK[BLOCKED]
    K -->|有效| L{"提交来自哪个步骤"}
    L -->|首次开发| Dev["CODE_READY · 继续 EXECUTING，排队写测试"]
    L -->|写测试或修复| Verify["PATCH_READY · 进入 VERIFYING"]
    J -->|失效| LOST
    K -->|失效| LOST
```

## 第 3 步，从 run_once 跟到 finish

在 PyCharm 中 Debug [test_run_once_queues_test_authoring_for_confirmed_candidate](../tests/workflow/test_harness.py)。这个测试模拟 SDK 和候选读取器，使用真实的 Worker、状态机和临时 SQLite。

```sh
(cd agent-workflow && ../.venv/bin/python -B -m unittest tests.workflow.test_harness.ExecutorTests.test_run_once_queues_test_authoring_for_confirmed_candidate tests.workflow.test_workflow_finish -v)
```

1. 在 [run_once](../src/agent_workflow/workflow/scheduling/runner.py) 的 `if not self.store.finish(...)` 前对比 `work.ticket`、`heartbeat.stop()` 返回的 `ticket` 和 `result`，确认事件是 `PATCH_READY`，轮次和候选都有值。
2. 步入 [finish](../src/agent_workflow/workflow/persistence/sqlite_worker.py)，核对 `write_tests`。首次开发提交被转为 `CODE_READY`，`execute-1` 变为 `SUCCEEDED`，任务仍为 `EXECUTING`，新步骤 `execute-2` 为 `PENDING`。写测试完成后才进入 `VERIFYING`。
3. 在[事务测试](../tests/workflow/test_workflow_finish.py)里运行 `test_event_failure_rolls_back_candidate_and_next_step`。最后一条 SQL 故意失败，退出事务后检查候选和下一步骤都已撤销，已确认的 Agent 轮次仍在。

## 第 4 步，复盘已经接通的交付流程

| 顺序 | 手写位置 | 先验证什么 |
| --- | --- | --- |
| 1 | [SQLiteWorkerStore.renew](workflow-recovery.md#renew) | 12 个练习用例全部通过。旧票据到期、过时或被接管都不能再续租 |
| 2 | [LeaseHeartbeat → run_once](workflow-recovery.md#heartbeat-tests) | 模拟慢调用、最后一次续租正在写入和异常退出。停止后取最新票据给 `finish` |
| 3 | [执行日志与失败原因](execution-journal.md#journal-path) | 先查日志，再读 SDK 事件，统一失败对象并原子落库。未知结果先暂停 |
| 4 | [有限重试与成功采纳](execution-journal.md#decisions) | 复习[到期领取](../tests/workflow/test_retry_claim.py)与[再次登记](execution-journal.md#retry-begin)，再从 `run_once` 跟到 `adopt`，采纳旧结果不消耗次数 |
| 5 | [复习 PollingWorker.run_forever](workflow-worker.md#outcomes) | 验证空闲等待、暂时故障退避和永久故障抛出。对比重新查队列与重放同一次执行的区别 |
| 6 | [受控工作区和交接](workflow-recovery.md#takeover) | 按步骤和代次隔离写入。用[真实 Git 实验](git-workspace-lab.md)验证未提交文件不会混入验收 |
| 7 | [独立验收与修复](python-agent/04-evaluation.md) | 对照 `VERIFY` 的领取、心跳、`_verify`、报告提交与有限修复 |
| 8 | [测试 Agent 写测试](automated-development.md) | 复用 `EXECUTE`，使用独立会话并限制变更范围。测试生成新提交后，重新验证最终 SHA |
| 9 | [授权与草稿交付](python-agent/02-workflow.md#task07) | 将授权绑定到提交和报告。按[交付设计](automated-development.md)区分推送、创建草稿与回执丢失，核实同一操作 |
| 10 | 持续调度与联调 | 从看板提交一次，Worker 持续领取直到 PR 已核对，或报告明确的停止原因。验证重启不重复写入 |

学习上述流程时先使用临时仓库。在受控测试项目中做真实联调前，确认 GitHub 授权范围、测试依赖以及推理费用。
