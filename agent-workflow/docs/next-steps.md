# 拆分以后，下一行写在哪里

[启动与安装](../README.md) · [原四天计划与 14 道题](python-agent-plan.md) · [自研 SDK 时序图](workflow-process.md#harness) · [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py)

**只写 [ExecutionJournal.latest](../src/agent_workflow/workflow/turn_store.py)，先让两条 [LatestTests](../tests/workflow/journal_lab.py) 通过。** 先读[如何查出最后一次登记](execution-journal.md#latest)。在 PyCharm 里观察空结果、`STARTED`、同一行更新后的 `COMPLETED`，再核对同秒两次尝试的序号。下面的命令从仓库根目录执行。

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_execution_journal -v)
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests -v)
```

第一组回归应通过。第二组在填入实现前会提示 `NotImplementedError`。两组均使用临时 SQLite，不用开服务、升级开发库或调用模型。

### 写 latest 前，先观察已经接通的执行器

1. 从仓库根目录运行 `(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_health tests.workflow.test_harness -v)`。测试不访问真实模型。在 [worker.main](../src/agent_workflow/workflow/worker.py) 看 `initialize`，在 `_claim_one` 看 `health.ensure_ready`。说明为什么健康检查失败时不会新增 `workflow_agent_turns`。
2. 需要检查本机配置时，运行 `(cd agent-workflow && ./infra/start.sh worker --profile ds_v1 --check)`。它用当前环境的凭据访问模型列表，不提交任务。对照[检查流程图](workflow-harness.md#health)，说出这个检查无法保证什么。
3. 在 [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 观察首次启动的 `DSH_PERMISSION_MODE` 和恢复时的 `permission_mode`，再检查 `check_before_input` 与唯一一次 `session.run(prompt)` 的先后顺序。比较领取前认证失败和 `begin` 后推理失败各能读到哪些日志。

4. 运行 `(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_worker_outcomes -v)`。在[调度结果与异常](workflow-worker.md#outcomes)的表格中找到空队列、查到候选后缺少密钥和失租三条路径。随后运行 `tests.workflow.test_harness.ExecutorTests.test_terminal_error_is_paused_without_exposing_raw_diagnostics`，对比 `PAUSED`、`FAILED` 和 `STARTED` 为什么可以同时出现。

### 第 06 题的七个练习步骤

| 顺序 | 打开哪里 | 练完应能解释什么 |
| ---: | --- | --- |
| 1 | [latest](execution-journal.md#latest) | 为什么第 4 代接管可能只读到 `attempt_no=2`、`epoch=3` |
| 2 | [DeepSeek 事件回放](execution-journal.md#harness-replay) | 503、429 重试成功后为何只有一条日志，401 为什么还停在 `STARTED` |
| 3 | [AttemptFailure](execution-journal.md#failure-evidence) | 如何区分提供方的 `AUTH` 和工作流的 `SDK_REJECTED`，如何携带调用编号 |
| 4 | [record_failure](execution-journal.md#failure-transaction) | 如何用最终票据写入一次失败，先完成未知暂停、永久阻塞、重复提交保护和回滚 |
| 5 | [RecoveryManager.decide](execution-journal.md#decisions) | 为什么已成功但未提交的结果要核实采纳，外部结果不明时要暂停 |
| 6 | [RetryPolicy.next_retry_at](execution-journal.md#retry-clock) | 如何计算等待时间并补齐第 4 步的延迟入队分支，运行完整 `PolicyTests` 和 `FailureTests` |
| 7 | [重新领取](execution-journal.md#retry-queue)与[采纳旧结果](execution-journal.md#adoption) | 先测到期领取和旧回执，再将适配器接入 `run_once`。失租或已采纳时均不重发 |

下面第 1～3 步用来复习现有调用链。需要检查租约时，另看[心跳时序图](workflow-recovery.md#heartbeat)。第 4 步是整个项目后续的学习路线。

## 第 1 步，观察 SDK 怎样返回一轮结果

```sh
(cd agent-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab -v)
```

在 [engine.run](../../agent-harness/src/agent_harness/engine.py) 和 [HarnessSession.run](../../agent-harness/src/agent_harness/harness/session.py) 打断点。观察 `EngineResult.turn_id` 与本轮四条消息一致，`model_calls=2`、`tool_calls=1`。校验轮次并退出保存上下文后，SDK 才返回成功。

## 第 2 步，观察工单怎样绑定 SDK 会话

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.executor_lab -v)
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.runtime_lab -v)
```

在 [begin 和 complete](../src/agent_workflow/workflow/turn_store.py) 分别停下。第一轮发送前只有日志里的 `sdk_session_id`，确认结果后任务上才有 `external_session_id`。恢复时沿用这个值，不能传 `run.session_id`。对照[完整时序图](workflow-harness.md)观察两次执行。测试使用隔离的临时库和本机回放服务。

```mermaid
flowchart TD
    Boot[初始化执行器，查找候选] -->|有候选| Gate{健康检查通过或已关闭吗}
    Boot -->|空队列| Idle[IDLE]
    Gate -->|否| Error[抛出 ExecutorUnavailableError，未产生尝试]
    Gate -->|是| Claim{竞争领取}
    Claim -->|失败| Conflict[CLAIM_CONFLICT]
    Claim -->|成功| A[核对身份和执行权]
    A -->|凭据失效| LOST
    A -->|数据缺失| Fault[抛出 WorkflowDataError]
    A -->|有效| P{首次领取这一步吗}
    P -->|是| Init[官方 SDK 子进程设置 DSH_PERMISSION_MODE]
    Init --> B{任务已绑定 SDK 会话吗}
    P -->|否| H[当前先请求暂停，等待核对]
    B -->|否| C[start_session]
    B -->|是| D[resume_session 显式传入权限]
    C --> E[登记 STARTED]
    D --> E
    E --> Lease{发送前仍持有租约吗}
    Lease -->|否| H
    Lease -->|是| F[执行一次 session.run]
    F -->|成功| G[原子确认回执与绑定]
    F -->|结果不确定| H
    H --> T{finish 复核票据}
    T -->|有效| PAUSE[记录 STEP_PAUSED，返回 PAUSED]
    T -->|失效| LOST[返回 LEASE_LOST，不能改业务状态]
    G --> I{有本步的有效提交吗}
    I -->|无| J[finish 提交 EXECUTION_BLOCKED]
    I -->|有| K[finish 提交 PATCH_READY]
    J -->|有效| BLOCK[BLOCKED]
    K -->|有效| L[返回 COMPLETED，任务为 VERIFYING]
    J -->|失效| LOST
    K -->|失效| LOST
```

## 第 3 步，从 run_once 跟到 finish

在 PyCharm 中 Debug [test_run_once_queues_verification_for_confirmed_candidate](../tests/workflow/test_harness.py)。这个测试模拟 SDK 和候选读取器，使用真实的 Worker、状态机和临时 SQLite。

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_harness.ExecutorTests.test_run_once_queues_verification_for_confirmed_candidate tests.workflow.test_workflow_finish -v)
```

1. 在 [run_once](../src/agent_workflow/workflow/worker.py) 的 `if not self.store.finish(...)` 前对比 `work.ticket`、`heartbeat.stop()` 返回的 `ticket` 和 `result`，确认事件是 `PATCH_READY`，轮次和候选都有值。
2. 步入 [finish](../src/agent_workflow/workflow/sqlite_worker.py)，对照 `run["confirmed_turn_id"]` 和 `result.turn_id`。观察同一事务里 `execute-1` 变为 `SUCCEEDED`，任务变为 `VERIFYING`，新步骤 `verify-1` 为 `PENDING`。
3. 在[事务测试](../tests/workflow/test_workflow_finish.py)里运行 `test_event_failure_rolls_back_candidate_and_verify_step`。最后一条 SQL 故意失败，退出事务后检查候选和验收步骤都已撤销，已确认的 Agent 轮次仍在。

## 第 4 步，把练习延伸到可交付任务

| 顺序 | 手写位置 | 先验证什么 |
| --- | --- | --- |
| 1 | [SQLiteWorkerStore.renew](workflow-recovery.md#renew) | 12 个练习用例全部通过。旧票据到期、过时或被接管都不能再续租 |
| 2 | [LeaseHeartbeat → run_once](workflow-recovery.md#heartbeat-tests) | 模拟慢调用、最后一次续租正在写入和异常退出。停止后取最新票据给 `finish` |
| 3 | [执行日志与失败原因](execution-journal.md#journal-path) | 先查日志，再读 SDK 事件，统一失败对象并原子落库。未知结果先暂停 |
| 4 | [有限重试与成功采纳](execution-journal.md#decisions) | 通过程序核实重做条件，补齐退避与领取。最后接入 Worker，采纳旧结果不消耗次数 |
| 5 | [复习 PollingWorker.run_forever](workflow-worker.md#outcomes) | 验证空闲等待、暂时故障退避和永久故障抛出。对比重新查队列与重放同一次执行的区别 |
| 6 | [受控工作区和交接](workflow-recovery.md#takeover) | 按步骤和代次隔离写入。确认旧调用停止后再切换 Harness，保留技术尝试次数 |
| 7 | [独立验收与修复](python-agent/04-evaluation.md) | 增加 `VERIFY` 的领取与快照验证，再写 `_verify`。修复保留会话，新步骤有新的轮次号 |
| 8 | [审批与交付](python-agent/02-workflow.md#task07) | 绑定提交和报告。远程写超时先核对，审批通过后才允许创建草稿 PR |

当前先不要同时写轮询、开放文件写入或接第三个 SDK。等两个执行器都能遵守同一个工作流协议，再考虑下一步。
