# 拆分以后，下一行写在哪里

[启动与安装](../README.md) · [原四天计划与 14 道题](python-agent-plan.md) · [自研 SDK 时序图](workflow-process.md#harness) · [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py)

**下一步手写 `SQLiteWorkerStore.finish()` 的 `PATCH_READY` 分支。** 两种 SDK 都已能创建会话、返回结构化结果和恢复历史。先调试一次成功绑定，再用临时库中的真实步骤票据练习原子提交。下面的命令从仓库根目录执行。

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
    I -->|有| K[下一步手写 PATCH_READY 事务]
    K --> L[VERIFYING 与 verify-1]
```

## 第 3 步，先为成功路径设计断言

给首个执行步骤准备候选 A。一个事务内核对有效票据与 COMPLETED 凭据，插入候选，调用 `transition` 取得 VERIFYING，清空租约并完成 execute-1，更新候选指针和版本，登记 verify-1 和事件。检查重复提交、租约过期、候选属于其他步骤、最后写事件失败四种情况。验收留给下一次调度。

## 第 4 步，把练习延伸到可交付任务

| 顺序 | 手写位置 | 先验证什么 |
| --- | --- | --- |
| 1 | [SQLiteWorkerStore.finish](../src/agent_workflow/workflow/sqlite_worker.py) 的 `PATCH_READY` 分支 | 先用测试构造属于本任务的候选。候选、指针、下一步骤与事件原子提交。重复票据和过期票据写不进去 |
| 2 | [renew 与 LeaseHeartbeat](../src/agent_workflow/workflow/worker.py) | 两个连接竞争，续租只延长截止时间。失租的旧进程不能保存结果 |
| 3 | [独立验收与修复](python-agent/04-evaluation.md) | 增加 `VERIFY` 的领取与快照验证，再写 `_verify`。修复保留会话，新步骤有新的轮次号 |
| 4 | [受控工作区和恢复](python-agent/03-delivery.md) | 每个任务隔离代码，独立校验真实 Git 提交。对 `STARTED` 和已完成但尚未提交的记录分别做恢复测试 |
| 5 | [审批与交付](python-agent/02-workflow.md#task07) | 绑定提交和报告。远程写超时先核对，审批通过后才允许创建草稿 PR |

当前先不要同时写轮询、开放文件写入或接第三个 SDK。等两个执行器都能遵守同一个工作流协议，再考虑下一步。
