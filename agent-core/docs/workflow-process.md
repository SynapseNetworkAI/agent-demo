# 领取之后，如何手写 _process 并接通 engine.run

[上一节 · 竞争领取](workflow-claim.md) · [Worker 全流程](workflow-worker.md) · [手写顺序](python-agent-plan.md#worker-path) · [分组测试](#tests)

先在 [worker.py](../src/agent_core/workflow/worker.py) 的 `result = self._process(work)` 打断点。假设工单 17 要修复磁盘告警，第一次领取的是 `execute-1`。**这次只要回答一个问题，已经领到的这一步由谁处理？** 先写分派，两个下游方法暂时保留占位符。第一组测试会代替它们返回结果。

下面两张图描述目标流程。当前代码已经能领到执行步骤，`_process` 及其下游、`finish` 仍留给你实现。可以先用[离线测试](#tests)分别走通每一段。

## A · _process 根据哪个字段做选择

`_claim_one` 已经完成抢占、重读和核验。展开返回的 `ClaimedStep`，对照[领域实体](../src/agent_core/workflow/entities.py)区分同名字段。

| 在调试器里看 | 第一次执行 | 后来验收 | 用途 |
| --- | --- | --- | --- |
| `work.snapshot.run.kind` | 缺陷修复 | 缺陷修复 | 看板上的任务分类 |
| `work.snapshot.run.status` | `EXECUTING` | `VERIFYING` | 整张工单所在阶段 |
| `work.step.status` | `RUNNING` | `RUNNING` | 这一步已被领取 |
| **`work.step.kind`** | **`StepKind.EXECUTE`** | **`StepKind.VERIFY`** | 选择处理方法 |
| `work.step.step_id` | `execute-1` | `verify-1` | 区分同一张卡上的不同工作 |
| `work.ticket.epoch` | 1 | 1 | 每个步骤各自计算领取次数 |

`worker.py` 顶部已有从 `agent_core.workflow.entities` 导入实体的语句。手写时可在这里补上 `StepKind`，用枚举成员分支。`WorkflowEvent` 来自 `workflow.state`，`Verdict` 来自 `workflow.entities`，后两者在 C、D 两步才会用到。

`_process` 只接收一个 `work`。按下面的顺序考虑每个出口，尤其留意把处理方法返回的 **同一个 `StepResult`** 交回 `run_once`。如果只调用方法而忘记返回，外层拿到的就是 `None`，里面的候选和轮次号都会丢失。

```mermaid
flowchart TD
    A["run_once 交入 ClaimedStep"] --> B{"_process 支持该类型？"}
    B -->|DELIVER 或 RECONCILE| X["拒绝 · ValueError"]
    B -->|EXECUTE 或 VERIFY| C{"接管且无恢复证据？"}
    C -->|是| P["暂停并记录原因"]
    C -->|否| D{"work.step.kind"}
    D -->|EXECUTE| E["_execute 调用执行器"]
    D -->|VERIFY| V["_verify 独立验收"]
    E --> R["把 StepResult 交回 run_once"]
    V --> R
    P --> R
    R --> F["store.finish 核验并提交"]
    F --> G["本次调度结束"]
```

**先分清接管和修复。** 下面是练习采用的保守处理方式，等有了可核实的恢复记录，再扩展接管逻辑。

| 领取结果 | 发生了什么 | 这次怎么处理 |
| --- | --- | --- |
| `execute-1 / epoch=1` | 首次领取 | 调用一次 `_execute` |
| `execute-1 / epoch=2` | 上一个 Worker 可能已经改过文件，甚至已经保存会话 | 没有恢复证据时，交回带 `error` 的 `StepResult`，`event=None`，不重复执行 |
| `execute-2 / epoch=1` | 验收失败后批准了一次新的修复 | 允许执行。即便 `retries_left=0`，本次修复机会也已经分配 |
| `verify-1 / epoch=1` | 等待验证第一次执行产出的版本 | 调用一次 `_verify`，无需再次启动模型 |

`event=None` 仍有一个结果对象，可以提交暂停原因。未支持的步骤则约定抛出 `ValueError`，让配置错误暴露出来。`_process` 不查询数据库，不调用 `transition`，也不自己领取下一步。

## B · _build_prompt 只拼本次需要交代的内容

从 `work.snapshot.run` 读取标题、验收条件、受控仓库名和目标分支。例如第一次提问可以表达成下面这样。

> 请检查 agent-demo 的 main 分支，修复磁盘告警边界。验收条件是剩余 20 GiB 不告警。

修复轮再检查 `work.snapshot.report`。报告要属于当前 `run_id`，绑定工单当前的 `candidate_sha`，结论为 `Verdict.FAIL`。从 `checks` 里选出 `passed=False` 的项，例如“20 GiB 仍然误报”。排除已经通过的项和其他版本的旧报告。把报告当作参考数据。旧对话由会话管理器加载，重复拼到提问里会浪费输入预算。

## C · _execute 把一次模型执行转成工作流结果

先调用 `_build_prompt(work)`，再把任务、当前步骤和提问交给 `self.executor.execute`。按 [AgentExecutor 协议](../src/agent_core/workflow/runner.py)，前两个参数依次是 `work.snapshot.run` 和 `work.step`，第三个参数 `prompt` 必须按关键字传入。这个注入点让你可以先用固定的 `AgentResult` 测试判断逻辑。

| 哪一层返回 | 返回类型 | 拿到的事实 |
| --- | --- | --- |
| [engine.run](../src/agent_core/engine.py) | `str` | 模型最终回答 |
| [EngineAgentExecutor.execute](../src/agent_core/workflow/executor.py) | `AgentResult` | 最终回答、已保存的 `turn_id`、可选的工作区候选 |
| `_execute` → `_process` | [StepResult](../src/agent_core/workflow/store.py) | 建议提交的事件、轮次和候选，或受阻原因 |
| `run_once` | `bool` | 本次 `finish` 是否成功提交，整张卡可能仍未完成 |

1. `CandidateReader` 负责从受控工作区核实提交。`_execute` 再核对候选的 `run_id`、`step_id` 是否属于本次执行。候选有效时提出 `PATCH_READY`，带上候选和真实的 `turn_id`。
2. 模型只回复“已提交”或候选属于其他任务、其他步骤时，提出 `EXECUTION_BLOCKED`，说明原因，保留已保存的 `turn_id`，不附带错误候选。不要从回答里提取 SHA。
3. 超时或保存失败时，还没有可信的 `AgentResult`。本练习让异常继续向外传播，禁止把它当作测试失败或成功提交。工具可能已有副作用，恢复前需要核对。

## D · _verify 只验证指定版本

从快照拿到候选，核对它的 `run_id` 和完整 `candidate_sha`。**候选的 `step_id` 是生产它的 `execute-1`，本次领取的 `step_id` 是 `verify-1`。** 如果在验收阶段继续要求两个步骤编号相同，就会拒绝正确的候选。

确认有 `self.verifier` 和有效候选，才将任务、候选交给 [Verifier.verify](../src/agent_core/workflow/runner.py)。收到报告后再次核对任务和 SHA。验收器负责确认必测项齐全，Worker 也应拒绝空的通过报告以及检查结果与结论冲突的报告。

| 验收情况 | `StepResult.event` | 还应携带 | 将来 `finish` 提交后的任务阶段 |
| --- | --- | --- | --- |
| 有效 `PASS` | `VERIFIED` | 当前报告 | `WAITING_APPROVAL` |
| 有效 `FAIL` | `TEST_FAILED` | 当前报告 | 仍有修复次数时回到 `EXECUTING`，否则进入 `BLOCKED` |
| 有效 `INCONCLUSIVE` | `None` | 当前报告和原因 | 暂停，等待核实 |
| 缺验收器、候选过期、报告错配或证据矛盾 | `None` | 原因，不附无效报告 | 暂停，等待核实 |

`_verify` 不生成 `turn_id`，也不修改 `retries_left`。`TEST_FAILED` 描述检查事实，是否还能修复由提交事务中的[状态机](../src/agent_core/workflow/state.py)决定。验收通过之后还要等人批准。

## E · 在 EngineAgentExecutor.execute 里接通引擎

打开 [executor.py](../src/agent_core/workflow/executor.py)，对照 [run_from_config](../src/agent_core/engine.py) 的装配顺序。这里需要保留对当前会话的访问，才能拿到刚生成的 `turn_id`。方法参数 `run` 已经是工单对象，可以按模块名使用 `engine.run`，避免同名冲突。

```mermaid
sequenceDiagram
    participant W as _execute
    participant A as 执行器
    participant S as 会话
    participant E as engine.run
    participant M as 模型
    participant C as 候选读取器
    W->>A: execute 传入任务、步骤、提问
    A->>S: open 恢复 s17，记录 start=2
    A->>A: 打开 ContextManager
    A->>E: 传入同一会话、上下文和工具
    E->>S: 生成 t2，追加 user
    E->>M: build 后第一次 decide
    M-->>E: Call，编号 c1
    E->>S: 追加请求，执行工具，追加结果
    E->>M: 再次 build 和 decide
    M-->>E: Answer
    E->>S: 追加最终回答
    E-->>A: 返回回答文本
    A->>S: snapshot 从下标 2 开始，核对 t2
    A->>S: 正常退出 with，保存本轮
    S-->>A: 保存成功
    opt 配置了候选读取器
        A->>C: find 核实本步骤的提交
        C-->>A: 候选或 None
    end
    A-->>W: AgentResult
```

### 1. 调用之前，把引擎的入参逐一对应好

| `engine.run` 参数 | 从哪里取 | 原因 |
| --- | --- | --- |
| `prompt` | 执行器收到的提问 | 引擎会自己追加一次 `user` |
| `model` | 优先复用 `self.model`，否则用 [create_model](../src/agent_core/models/factory.py) 和 `self.registry`、`self.settings.model` | 保持模型适配器和工具描述一致 |
| `tools` | `self.registry.tools()` | 执行需要可调用的函数，`schemas()` 只描述名称与参数 |
| `max_steps`、`timeout` | `self.settings.agent` 下的同名字段 | 限制一次引擎运行中的模型决策次数和时间 |
| `session` | [SessionManager](../src/agent_core/session/manager.py) 使用 `self.settings.session`，按 `run.session_id` 打开 | 修复轮沿用工单会话 |
| `context_manager` | [ContextManager.open](../src/agent_core/context/manager.py) 使用同一个 `model` 和 `self.settings` | 每次模型决策前重新选择输入消息 |

每个执行步骤只调一次 `engine.run`。上图示例中的两次 `decide` 发生在同一次引擎调用中。模型直接回答时只有一次 `decide`，本轮仍有独立的 `turn_id`。

### 2. 引擎返回之后，在会话内识别本轮

打开 `s17` 后已有两条消息，所以调用引擎前记录的 `session.message_count` 是 2。下表用 `t1`、`t2` 简写真实轮次号。

| 下标 | role | 内容 | turn_id | call_id |
| --- | --- | --- | --- | --- |
| 0 | user | 旧问题 | t1 | 空 |
| 1 | assistant | 旧回答 | t1 | 空 |
| 2 | user | 检查边界 | t2 | 空 |
| 3 | assistant | 请求 read_limit | t2 | c1 |
| 4 | tool | 20 GiB | t2 | c1 |
| 5 | assistant | 检查完毕 | t2 | 空 |

`_turn_id` 只看 `session.snapshot(start)`，这里正好取出下标 2 到 5。先排除空片段和缺失的轮次号，然后复用 [validate_turn](../src/agent_core/session/store.py) 检查首尾、轮次一致性和工具配对。最后一条 `assistant` 若带有 `call_id`，说明工具流程还没结束。测试约定无效片段抛出 `ValueError`。

### 3. 退出会话后，确认保存和提交的边界

1. **领取事务 A** 已经结束。任务为 `EXECUTING`，步骤为 `RUNNING`。调用模型期间不持有该写锁。
2. **会话保存** 依赖 SQLite 和 `auto_save=true`。正常退出 `SessionManager.open` 才会保存新增轮次。此时另一条连接能读到 `t2`，工作流步骤的 `turn_id` 仍可能为空。退出失败就停止，不查询候选。
3. **工作流事务 B** 由 `run_once` 调用 `store.finish` 发起。设计上它要重验租约、版本和期限，再关联轮次、保存证据并按事件迁移。若事件为 `PATCH_READY`，此时才创建待领取的 `verify-1`。下一次调度再验收。

假如进程在第 2 和第 3 步之间退出，会话可能已经保存。下一位 Worker 只能证明自己接管了 `execute-1`，无法单靠“最后一条回答”确认上次改了什么。这正是 A 里单独测试 `epoch=2` 的原因。

<a id="tests"></a>

## 按方法逐组自测

工作目录使用 `agent-core`。先跑已经能通过的观察用例，能看到真实领取、引擎调用和临时 SQLite 会话。它手动连接已有模块，绕过尚待手写的执行器。模型和工具都使用固定返回值，测试不访问在线服务。

```sh
.venv/bin/python -m unittest tests.workflow.test_workflow_worker.WorkerEntryTests.test_engine_turn_can_be_saved_before_workflow_finish -v
```

再打开 [process_lab.py](../tests/workflow/process_lab.py) 和 [executor_lab.py](../tests/workflow/executor_lab.py)。这两个文件需要显式指定，默认 `unittest discover` 不会运行它们。直接在 PyCharm 里 Debug 单个方法也可以。占位符会报 `NotImplementedError`，写完当前方法再跑同一组，不用先补全整个 Worker。

```sh
# A · 先让这 5 个分派测试通过，两个下游已替换
.venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v
# B、C、D · 分别检查提问、执行结果和验收报告
.venv/bin/python -m unittest tests.workflow.process_lab.PromptTests -v
.venv/bin/python -m unittest tests.workflow.process_lab.ExecuteTests -v
.venv/bin/python -m unittest tests.workflow.process_lab.VerifyTests -v
# E · 先测新增消息，再测真实引擎、会话提交顺序和异常路径
.venv/bin/python -m unittest tests.workflow.executor_lab.TurnIdTests -v
.venv/bin/python -m unittest tests.workflow.executor_lab.EngineExecutorTests -v
# 串联 · 从 _process 到真实 engine.run，检查只有回答、没有候选时的结果
.venv/bin/python -m unittest tests.workflow.executor_lab.ProcessEngineTests -v
```

**第一个断点**放在 `ProcessTests.test_execute_forwards_the_same_work_and_result` 调用 `_process` 的那一行。单步进入，查看 `work.step.kind`。返回后，检查 `_execute` 被调用一次、`_verify` 零次、返回对象身份保持不变。再看 `test_verify_never_starts_another_agent_turn`，调用次数正好相反。

## 什么时候可以从 main 真正跑到验收

当前 [main](../src/agent_core/workflow/worker.py) 使用默认工具且没有配置候选读取器和验收器。`--add` 只添加一张卡，调度仍按整个队列顺序进行。真实模型即便回答“已完成”，也可能没有任何可验收提交。以上测试只到 `StepResult` 或各自验证已实现的边界。

后续依次完成以下工作，再用独立练习库测试整条链路。

1. 接入受控工作区和候选读取器，完成 [SQLiteWorkerStore.finish](../src/agent_core/workflow/sqlite_worker.py) 的结果提交和下一步入队。补齐续租与失租处理，默认 30 秒的租约可能早于模型调用结束。
2. 注入独立验收器。`SQLiteWorkerStore.__init__` 目前只接受 `EXECUTE`，`_find_candidate` 只放行 `PENDING / EXECUTING`。开放验收时，要把 `VERIFY` 与 `VERIFYING` 配对，覆盖首次领取和过期接管。`claim` 也会复用这段查询。
3. `_claim_one` 现在只接受 `EXECUTING` 快照。以后要按步骤类型核验相应的任务阶段，保留原有版本、持有人、代次、状态和期限检查。验收领取不能重复触发 `CLAIMED`。最后测试第一次调度提交候选、第二次调度验收、验收通过后等待人工批准。
