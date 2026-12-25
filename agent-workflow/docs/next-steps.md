# 拆分以后，下一行写在哪里

[启动与安装](../README.md) · [原四天计划与 14 道题](python-agent-plan.md) · [自研 SDK 时序图](workflow-process.md#harness) · [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py)

**先修已手写的 `_execute`，再从调用方开始写 `EngineAgentExecutor.execute`。** 之前你已经完成了领取、分派、提问和正常无候选分支。先用一个工作流测试看清为什么要调用 SDK，随后再进入自研循环。下面每一条命令都从仓库根目录独立执行。

## 第 0 步，先看到一次完整的只读执行

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.runtime_lab -v)
```

PyCharm 打开仓库根目录，解释器选择 `.venv/bin/python`。对 [runtime_lab.py](../tests/workflow/runtime_lab.py) 的 `main([])` 打断点，单步进入 [worker.py](../src/agent_workflow/workflow/worker.py)。测试只替换模型服务，真实启动官方 SDK。不要直接在自己的队列上重放同一张卡。

```mermaid
flowchart TD
    API["FastAPI 创建任务，固定 harness_profile"] --> P["PENDING"]
    P --> C["next_step 找候选，claim 在事务内复查"]
    C --> W["EXECUTING · _process → _execute"]
    W --> B{"本进程注入的 AgentExecutor"}
    B -->|ds_v1| DS["DeepSeekHarnessExecutor"]
    DS --> S["创建或恢复外部会话"]
    S --> J["写入 STARTED 并绑定外部会话"]
    J --> R["只读运行，核对 completed 和会话号"]
    R --> D["写入 COMPLETED 和外部轮次"]
    B -->|local_v1 手写| L["EngineAgentExecutor → AgentHarness.run"]
    L --> E["engine.run → _turn_id → 会话保存"]
    D --> A["AgentResult"]
    E --> A
    A --> K{"有可核验的本步候选吗"}
    K -->|无| X["EXECUTION_BLOCKED → BLOCKED"]
    K -->|有，待手写| V["PATCH_READY → VERIFYING → 独立验收"]
    R -->|中断或证据不明| U["停止派发，核实上次执行"]
```

断点看四次数据变化。

| 观察点 | 预期 |
| --- | --- |
| [提交事务](../src/agent_workflow/workflow/sqlite_tasks.py) | 任务有自己的 `session_id`，配置是 `ds_v1`，外部会话为空 |
| [begin](../src/agent_workflow/workflow/turn_store.py) 返回后 | 已绑定 `external_session_id`，本地 `turn_id` 独立生成，状态为 `STARTED` |
| [complete](../src/agent_workflow/workflow/turn_store.py) 返回后 | 同一条记录为 `COMPLETED`，运行时轮次为 1，此时尚未提交工作流结果 |
| [finish](../src/agent_workflow/workflow/sqlite_worker.py) 返回后 | 本步释放租约，任务受阻。测试重启官方进程恢复同一会话，返回轮次 2 |

`COMPLETED` 证明一次 SDK 输入正常结束。`BLOCKED` 表示研发任务没有获得候选提交。二者可以同时成立。测试最后一次恢复只验证 SDK，不会给工作流伪造 `execute-2`。

## 第 1 步，修复候选归属校验

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.process_lab.ExecuteTests -v)
```

打开 [Worker._execute](../src/agent_workflow/workflow/worker.py)。输入来自任务 17、步骤 `execute-1`，依次代入任务 18 的候选和步骤 `execute-2` 的候选。当前最后一个返回分支仍会带回不匹配的对象。保留对话轮次和错误说明，确保下游拿不到无效候选。通过后继续。

## 第 2 步，先写工作流适配器

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.executor_lab.AdapterTests -v)
```

在 [EngineAgentExecutor.execute](../src/agent_workflow/workflow/executor.py) 的注释处开始。当前测试用 SDK 替身，不要求先完成引擎封装。想清楚 `run.session_id` 从哪来、哪两种返回值要拒绝、候选什么时候才能查。通过标准是 SDK 恰好调用一次，失败时不查候选，成功时把回答和轮次原样交回。

## 第 3 步，进入自研 SDK

```sh
(cd agent-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.TurnIdTests -v)
(cd agent-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.HarnessRunTests -v)
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.executor_lab.EngineExecutorTests tests.workflow.executor_lab.ProcessEngineTests -v)
```

在 [sdk.py](../../agent-harness/src/agent_harness/harness/sdk.py) 先写 `_turn_id`，再写 `run`。旧会话有两条消息，本轮经历一次工具调用和最终回答。先预测 `snapshot(2)` 有几条、几次 `decide`、几个 `turn_id`。预期为 4 条、2 次、1 个。再模拟写库失败，确认候选读取器没有被调用。

## 第 4 步，把练习延伸到可交付任务

| 顺序 | 手写位置 | 先验证什么 |
| --- | --- | --- |
| 1 | [SQLiteWorkerStore.finish](../src/agent_workflow/workflow/sqlite_worker.py) 的 `PATCH_READY` 分支 | 先用测试构造属于本任务的候选。候选、指针、下一步骤与事件原子提交。重复票据和过期票据写不进去 |
| 2 | [renew 与 LeaseHeartbeat](../src/agent_workflow/workflow/worker.py) | 两个连接竞争，续租只延长截止时间。失租的旧进程不能保存结果 |
| 3 | [独立验收与修复](python-agent/04-evaluation.md) | 增加 `VERIFY` 的领取与快照验证，再写 `_verify`。修复保留会话，新步骤有新的轮次号 |
| 4 | [受控工作区和恢复](python-agent/03-delivery.md) | 每个任务隔离代码，独立校验真实 Git 提交。对 `STARTED` 和已完成但尚未提交的记录分别做恢复测试 |
| 5 | [审批与交付](python-agent/02-workflow.md#task07) | 绑定提交和报告。远程写超时先核对，审批通过后才允许创建草稿 PR |

当前先不要同时写轮询、开放文件写入或接第三个 SDK。等两个执行器都能遵守同一个工作流协议，再考虑下一步。
