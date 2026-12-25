# 拆分以后，下一行写在哪里

[启动与安装](../README.md) · [原四天计划与 14 道题](python-agent-plan.md) · [自研 SDK 时序图](workflow-process.md#harness) · [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py)

**先调试 `SQLiteWorkerStore.finish()` 的成功分支，再手写 `renew()`。** 两种 SDK 都已能创建会话、返回结构化结果和恢复历史。下面的命令从仓库根目录执行。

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
    A[领取 EXECUTE] --> B{任务已绑定 SDK 会话吗}
    B -->|否| C[start_session]
    B -->|是| D[resume_session]
    C --> E[登记 STARTED]
    D --> E
    E --> F[执行 session.run]
    F -->|成功| G[原子确认回执与绑定]
    F -->|不确定| H[暂停并核对]
    G --> I{有本步的有效提交吗}
    I -->|无| J[BLOCKED]
    I -->|有| K[finish 提交 PATCH_READY]
    K --> L[VERIFYING 与 verify-1]
```

## 第 3 步，从 run_once 跟到 finish

在 PyCharm 中 Debug [test_run_once_queues_verification_for_confirmed_candidate](../tests/workflow/test_harness.py)。这个测试模拟 SDK 和候选读取器，使用真实的 Worker、状态机和临时 SQLite。

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_harness.ExecutorTests.test_run_once_queues_verification_for_confirmed_candidate tests.workflow.test_workflow_finish -v)
```

1. 在 [run_once](../src/agent_workflow/workflow/worker.py) 的 `return self.store.finish(...)` 前展开 `work.ticket` 和 `result`，确认事件是 `PATCH_READY`，轮次和候选都有值。
2. 步入 [finish](../src/agent_workflow/workflow/sqlite_worker.py)，对照 `run["confirmed_turn_id"]` 和 `result.turn_id`。观察同一事务里 `execute-1` 变为 `SUCCEEDED`，任务变为 `VERIFYING`，新步骤 `verify-1` 为 `PENDING`。
3. 在[事务测试](../tests/workflow/test_workflow_finish.py)里运行 `test_event_failure_rolls_back_candidate_and_verify_step`。最后一条 SQL 故意失败，退出事务后检查候选和验收步骤都已撤销，已确认的 Agent 轮次仍在。

## 第 4 步，把练习延伸到可交付任务

| 顺序 | 手写位置 | 先验证什么 |
| --- | --- | --- |
| 1 | [SQLiteWorkerStore.renew](../src/agent_workflow/workflow/sqlite_worker.py) | 续租只延长截止时间，失租的旧进程不能保存结果 |
| 2 | [LeaseHeartbeat](../src/agent_workflow/workflow/worker.py) | 后台续租使用独立连接，提交结果时传入最新票据 |
| 3 | [独立验收与修复](python-agent/04-evaluation.md) | 增加 `VERIFY` 的领取与快照验证，再写 `_verify`。修复保留会话，新步骤有新的轮次号 |
| 4 | [受控工作区和恢复](python-agent/03-delivery.md) | 每个任务隔离代码，独立校验真实 Git 提交。对 `STARTED` 和已完成但尚未提交的记录分别做恢复测试 |
| 5 | [审批与交付](python-agent/02-workflow.md#task07) | 绑定提交和报告。远程写超时先核对，审批通过后才允许创建草稿 PR |

当前先不要同时写轮询、开放文件写入或接第三个 SDK。等两个执行器都能遵守同一个工作流协议，再考虑下一步。
