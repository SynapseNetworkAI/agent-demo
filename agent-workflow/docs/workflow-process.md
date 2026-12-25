# 领取之后，如何手写 _process 并接通 engine.run

[上一节 · 竞争领取](workflow-claim.md) · [Worker 全流程](workflow-worker.md) · [手写顺序](python-agent-plan.md#worker-path) · [分组测试](#tests)

先在 [worker.py](../src/agent_workflow/workflow/worker.py) 的 `result = self._process(work)` 打断点。假设工单 17 要修复磁盘告警，第一次领取的是 `execute-1`。**这次只要回答一个问题，已经领到的这一步由谁处理？** 先写分派，两个下游方法暂时保留占位符。第一组测试会代替它们返回结果。

下面的图描述目标流程。写完分派和提问后，直接从 [C · 把执行结果交给工作流](#execute) 继续。每一段都可以用[离线测试](#tests)独立调试。

## A · _process 根据哪个字段做选择

`_claim_one` 已经完成抢占、重读和核验。展开返回的 `ClaimedStep`，对照[领域实体](../src/agent_workflow/workflow/entities.py)区分同名字段。

| 在调试器里看 | 第一次执行 | 后来验收 | 用途 |
| --- | --- | --- | --- |
| `work.snapshot.run.kind` | 缺陷修复 | 缺陷修复 | 看板上的任务分类 |
| `work.snapshot.run.status` | `EXECUTING` | `VERIFYING` | 整张工单所在阶段 |
| `work.step.status` | `RUNNING` | `RUNNING` | 这一步已被领取 |
| **`work.step.kind`** | **`StepKind.EXECUTE`** | **`StepKind.VERIFY`** | 选择处理方法 |
| `work.step.step_id` | `execute-1` | `verify-1` | 区分同一张卡上的不同工作 |
| `work.ticket.epoch` | 1 | 1 | 每个步骤各自计算领取次数 |

`worker.py` 顶部已有从 `agent_workflow.workflow.entities` 导入实体的语句。手写时可在这里补上 `StepKind`，用枚举成员分支。`WorkflowEvent` 来自 `workflow.state`，`Verdict` 来自 `workflow.entities`，后两者在 C、D 两步才会用到。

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

<a id="execute"></a>

## C · _execute 把一次模型执行转成工作流结果

打开 [worker.py 的 DefaultWorkflowRunner](../src/agent_workflow/workflow/worker.py)，找到手写 C。假设工单 17 的 `execute-1` 刚被领取。即使模型回答“已修改”，验收器还需要知道**要检查哪个具体提交**。这就是 `_execute` 的判断依据。

### 1. 谁调用谁

| 名称 | 在哪一层 | 负责什么 |
| --- | --- | --- |
| `_execute(work)` | Worker | 准备提问，调用执行器，判断是否有可交给验收的候选提交 |
| [AgentExecutor.execute](../src/agent_workflow/workflow/runner.py) | 接口 | 用 `Protocol` 约定输入参数和返回对象 |
| [EngineAgentExecutor.execute](../src/agent_workflow/workflow/executor.py) | 具体执行器 | 调用本地 SDK，核对返回值并读取候选提交 |
| [AgentHarness.run](../../agent-harness/src/agent_harness/harness/sdk.py) | 自研 SDK | 打开会话和上下文，调用引擎，识别真实轮次并按配置保存 |
| [engine.run](../../agent-harness/src/agent_harness/engine.py) | 引擎 | 一轮提问中可以多次请求模型和执行工具，最后返回回答文本 |

[main](../src/agent_workflow/workflow/worker.py) 创建 Runner 时把执行器传给了 `executor` 字段。因此使用已有的 **`self.executor.execute`**，无需实例化协议或重新创建执行器。在单元测试里，同一个字段接收的是模拟执行器。两者遵守相同的调用约定。

### 2. 准备三个实参，只调用一次

先把完整的 `work` 交给 `self._build_prompt`，保存返回的提问文本。接着按下表把三个值交给执行器。

| 协议参数 | 取值来源 | 本例中能看到什么 |
| --- | --- | --- |
| 第一个参数 `run` | `work.snapshot.run` | 整个工单对象，包含 `run_id=17` 和 `session_id=s17` |
| 第二个参数 `step` | `work.step` | 本次领取的步骤对象，包含 `step_id=execute-1` |
| 关键字参数 `prompt` | 刚生成的提问文本 | 测试中固定为“检查告警边界” |

调用实例方法时，Python 会自动传入 `self`。协议签名中的 `*` 表示它后面的 `prompt` 必须写参数名。前两个参数需要完整对象，只传数字 17 和字符串 `execute-1` 会丢掉会话和步骤信息。

### 3. 判断执行器带回了什么

```mermaid
flowchart TD
    A["_process 选中 EXECUTE"] --> B["_execute 调用 _build_prompt"]
    B --> C["调用一次<br/>self.executor.execute"]
    C -->|抛出异常| X["向外传播，停止本次处理"]
    C -->|返回 AgentResult| D{"本次有候选提交吗？"}
    D -->|有| E{"任务号和步骤号都匹配？"}
    D -->|没有| F["EXECUTION_BLOCKED<br/>保留轮次和受阻原因"]
    E -->|否| F
    E -->|是| G["PATCH_READY<br/>保留轮次和候选"]
    F --> H["_process 返回 StepResult"]
    G --> H
    H --> I["run_once 调用 store.finish"]
```

[AgentResult](../src/agent_workflow/workflow/runner.py) 记录引擎和工作区已经产生的事实。[StepResult](../src/agent_workflow/workflow/store.py) 告诉仓储这一步要提交哪个事件及其证据。把两个对象放在一起看，只有部分字段需要传递。

| `StepResult` 字段 | 本步有有效候选 | 正常回答，但缺少可用候选 |
| --- | --- | --- |
| `event` | `WorkflowEvent.PATCH_READY` | `WorkflowEvent.EXECUTION_BLOCKED` |
| `turn_id` | 沿用执行器返回的轮次号 | 仍然沿用该轮次号，方便回看对话 |
| `candidate` | 保留执行器返回的候选对象 | 留空，不能把错配的候选交给仓储 |
| `error` | 留空 | 说明没有提交、任务号不符或步骤号不符 |
| `report`、`operation` | 均留空 | 均留空 |

构造 `StepResult` 时按字段名传值，它的定义使用了 `kw_only=True`。注意从 [state.py](../src/agent_workflow/workflow/state.py) 找到 `WorkflowEvent`。这里要交回事件，`VERIFYING` 和 `BLOCKED` 是以后由状态机计算的任务阶段。

等 [finish](../src/agent_workflow/workflow/sqlite_worker.py) 实现后，`run_once` 才能根据提交结果返回布尔值。即使本次记录的是受阻原因，只要结果成功写入，`run_once` 也会返回 `True`。整张工单能否进入验收要看已提交的事件。

**回答文本去哪里了？** `AgentResult.answer` 已经作为最后一条助手消息保存在会话里，`StepResult` 没有 `answer` 字段。即便回答包含一串像提交号的文字，也只能用执行器从受控工作区取得的候选作为验收依据。

### 4. 用修复轮理解为什么要检查两个编号

假设 `execute-1` 产生提交 A，验收失败后你领到 `execute-2`。此时 `work.snapshot.candidate` 可能仍指向 A。它能帮助构造修复提问，却无法证明本轮有了新修改。判断时要看本次返回的 `AgentResult.candidate`。

| 执行器带回的候选 | 判断 | 提交事件 |
| --- | --- | --- |
| 工单 17，步骤 `execute-2`，提交 B | 属于这次修复 | `PATCH_READY` |
| 工单 17，步骤 `execute-1`，提交 A | 同一工单的旧步骤 | `EXECUTION_BLOCKED` |
| 工单 18，步骤 `execute-2` | 其他工单也可能有同名步骤 | `EXECUTION_BLOCKED` |
| 没有候选，回答是“已提交” | 缺少可独立验收的提交 | `EXECUTION_BLOCKED` |

先确认候选存在，再读取它的两个编号。与当前任务的 `run_id`、当前步骤的 `step_id` 分别比较。候选的真实性由 [CandidateReader](../src/agent_workflow/workflow/executor.py) 在受控工作区核实。不要要求新提交 B 的 SHA 等于快照中的旧 SHA。

执行器抛出异常时走图中另一条路径。例如保存会话失败，调用方拿不到可信的 `AgentResult`。这时让异常向外传播，`run_once` 不会执行后面的 `finish`。工具可能已修改文件，恢复前需要核对。当前方法不自动重试，不调用 `_verify`、`transition` 或 `finish`。

### 5. 在 PyCharm 调试这一步

从 [ExecuteTests](../tests/workflow/process_lab.py) 运行单个测试。该组固定了提问和执行器返回值，适合先写 Worker，之后再接真实引擎。

1. 先运行 `test_candidate_is_forwarded_with_the_saved_turn`。在调用执行器之前检查参数，单步返回后展开结果，应看到 `turn_id=t1`、工单 17 和 `execute-1` 的候选。返回后测试会检查提问与执行器各调用一次，验收器零次。
2. 再运行 `test_text_or_another_steps_candidate_cannot_start_verification`。三次输入分别是无候选、其他任务、其他步骤。三次都应保留 `t1`，给出受阻原因，并清空候选。
3. 两项通过后再进入 E 节写真实执行器。接入引擎时才处理会话和模型调用，`_execute` 的分支不需要随模型供应商变化。

在 `agent-workflow` 目录单独验证这两项。

```sh
../.venv/bin/python -m unittest tests.workflow.process_lab.ExecuteTests -v
```

## D · _verify 只验证指定版本

从快照拿到候选，核对它的 `run_id` 和完整 `candidate_sha`。**候选的 `step_id` 是生产它的 `execute-1`，本次领取的 `step_id` 是 `verify-1`。** 如果在验收阶段继续要求两个步骤编号相同，就会拒绝正确的候选。

确认有 `self.verifier` 和有效候选，才将任务、候选交给 [Verifier.verify](../src/agent_workflow/workflow/runner.py)。收到报告后再次核对任务和 SHA。验收器负责确认必测项齐全，Worker 也应拒绝空的通过报告以及检查结果与结论冲突的报告。

| 验收情况 | `StepResult.event` | 还应携带 | 将来 `finish` 提交后的任务阶段 |
| --- | --- | --- | --- |
| 有效 `PASS` | `VERIFIED` | 当前报告 | `WAITING_APPROVAL` |
| 有效 `FAIL` | `TEST_FAILED` | 当前报告 | 仍有修复次数时回到 `EXECUTING`，否则进入 `BLOCKED` |
| 有效 `INCONCLUSIVE` | `None` | 当前报告和原因 | 暂停，等待核实 |
| 缺验收器、候选过期、报告错配或证据矛盾 | `None` | 原因，不附无效报告 | 暂停，等待核实 |

`_verify` 不生成 `turn_id`，也不修改 `retries_left`。`TEST_FAILED` 描述检查事实，是否还能修复由提交事务中的[状态机](../src/agent_workflow/workflow/state.py)决定。验收通过之后还要等人批准。

<a id="harness"></a>

## E · EngineAgentExecutor 如何调用自研 SDK

[main](../src/agent_workflow/workflow/worker.py) 通过 [create_executor](../src/agent_workflow/bootstrap.py) 装配适配器。本节只讲 `local_v1` 自研分支。默认 `ds_v1` 会走[官方 SDK 路径](next-steps.md)。Worker 只依赖 `AgentExecutor`，下图描述三个手写方法完成后的顺序。

**先看调用点。** 在 [EngineAgentExecutor.execute](../src/agent_workflow/workflow/executor.py) 中，`run` 是当前工单，`self.harness.run` 是方法。把 `_build_prompt` 已经拼好的提问原样交给它。

```python
result = self.harness.run(prompt, session_id=run.session_id, workspace=self.workspace)
```

[SDK 公开入口](../../agent-harness/src/agent_harness/harness/__init__.py) 导出三个类型。`Harness` 用 Protocol 约定调用方式，`AgentHarness` 是要手写的本地实现，`HarnessResult` 只带回会话号、轮次号和回答。`workspace` 预留给受控工具，当前入口未绑定项目目录，默认传 `None`。路径本身不提供隔离，不能把仓库别名当成本地路径，也无需把它传给 `engine.run`。

```mermaid
sequenceDiagram
    participant W as _execute
    participant A as 执行器
    participant H as AgentHarness
    participant S as 会话
    participant E as engine.run
    participant M as 模型
    participant C as 候选读取器
    W->>A: execute 传入任务、步骤、提问
    A->>H: run 传入提问、s17、工作区
    H->>S: open 恢复 s17
    H->>H: 打开上下文，记录 start=2
    H->>E: 传入会话、上下文和工具
    E->>S: 生成 t2，追加 user
    E->>M: build 后第一次 decide
    M-->>E: Call，编号 c1
    E->>S: 追加请求，执行工具，追加结果
    E->>M: 再次 build 和 decide
    M-->>E: Answer
    E->>S: 追加最终回答
    E-->>H: 回答文本
    H->>S: snapshot 从下标 2 开始，核对 t2
    H->>S: 正常退出 with，保存本轮
    S-->>H: 保存成功
    H-->>A: HarnessResult 含 s17、t2、回答
    A->>A: 校验会话号和轮次号
    opt 配置了候选读取器
        A->>C: find 核实本步骤的提交
        C-->>A: 候选或 None
    end
    A-->>W: AgentResult
```

### 1. SDK 如何准备引擎入参

下面的 `self` 指 [AgentHarness](../../agent-harness/src/agent_harness/harness/sdk.py)。参考 [run_from_config](../../agent-harness/src/agent_harness/engine.py) 的装配顺序。SDK 已经拿到了配置，直接使用它，保留会话对象以定位本次追加的消息。

| `engine.run` 参数 | 从哪里取 | 原因 |
| --- | --- | --- |
| `prompt` | 执行器收到的提问 | 引擎会自己追加一次 `user` |
| `model` | 优先复用 `self.model`，否则用 [create_model](../../agent-harness/src/agent_harness/models/factory.py) 和 `self.registry`、`self.settings.model` | 保持模型适配器和工具描述一致 |
| `tools` | `self.registry.tools()` | 执行需要可调用的函数，`schemas()` 只描述名称与参数 |
| `max_steps`、`timeout` | `self.settings.agent` 下的同名字段 | 限制一次引擎运行中的模型决策次数和时间 |
| `session` | [SessionManager](../../agent-harness/src/agent_harness/session/manager.py) 使用 `self.settings.session`，按本次传入的 `session_id` 打开 | 修复轮沿用工单会话 |
| `context_manager` | [ContextManager.open](../../agent-harness/src/agent_harness/context/manager.py) 使用同一个 `model` 和 `self.settings` | 每次模型决策前重新选择输入消息 |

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

`_turn_id` 只看 `session.snapshot(start)`，这里正好取出下标 2 到 5。先排除空片段和缺失的轮次号，然后复用 [validate_turn](../../agent-harness/src/agent_harness/session/store.py) 检查首尾、轮次一致性和工具配对。最后一条 `assistant` 若带有 `call_id`，说明工具流程还没结束。测试约定无效片段抛出 `ValueError`。

### 3. 执行器如何处理 SDK 的返回值

| 读取什么 | 用在哪里 | 异常或缺失时怎么办 |
| --- | --- | --- |
| `result.session_id` | 与 `run.session_id` 比对 | 不一致就抛出 `ValueError`，不查询候选 |
| `result.turn_id` | 原样交给 `AgentResult.turn_id` | 空串或纯空白也抛出 `ValueError` |
| `result.answer` | 原样交给 `AgentResult.answer` | 只作为回答，不能从中提取 Git 提交 |
| `self.candidates.find(run, step)` | 独立取得 `AgentResult.candidate` | 未配置读取器或未查到提交时保留 `None`，仍返回本轮回答 |

SDK 抛错时直接传播，不查候选、不重复调用。成功时由 `_execute` 继续核对候选的任务号与步骤号，并选择事件。举例来说，模型说“已修复”但没有提交，仍然有 `t2`，事件应为 `EXECUTION_BLOCKED`，候选为空。

### 4. 会话保存与工作流提交的边界

1. **领取事务 A** 已经结束。任务为 `EXECUTING`，步骤为 `RUNNING`。调用模型期间不持有该写锁。
2. **会话保存** 依赖 SQLite 和 `auto_save=true`。正常退出 `SessionManager.open` 才会保存新增轮次。此时另一条连接能读到 `t2`，工作流步骤的 `turn_id` 仍可能为空。退出失败就停止，不查询候选。
3. **工作流事务 B** 由 `run_once` 调用 `store.finish` 发起。设计上它要重验租约、版本和期限，再关联轮次、保存证据并按事件迁移。若事件为 `PATCH_READY`，此时才创建待领取的 `verify-1`。下一次调度再验收。

假如进程在第 2 和第 3 步之间退出，会话可能已经保存。下一位 Worker 只能证明自己接管了 `execute-1`，无法单靠“最后一条回答”确认上次改了什么。这正是 A 里单独测试 `epoch=2` 的原因。

<a id="tests"></a>

## 按方法逐组自测

工作目录使用 `agent-workflow`。先跑已经能通过的观察用例，能看到真实领取、引擎调用和临时 SQLite 会话。它手动连接已有模块，绕过尚待手写的执行器。模型和工具都使用固定返回值，测试不访问在线服务。

```sh
../.venv/bin/python -m unittest tests.workflow.test_workflow_worker.WorkerEntryTests.test_engine_turn_can_be_saved_before_workflow_finish -v
```

再打开 [process_lab.py](../tests/workflow/process_lab.py)、[harness_lab.py](../../agent-harness/tests/harness/harness_lab.py) 和 [executor_lab.py](../tests/workflow/executor_lab.py)。这三个文件需要显式指定，默认 `unittest discover` 不会运行它们。直接在 PyCharm 里 Debug 单个方法也可以。占位符会报 `NotImplementedError`，写完当前方法再跑同一组，不用先补全整个 Worker。

```sh
# A · 先让这 5 个分派测试通过，两个下游已替换
../.venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v
# B、C、D · 分别检查提问、执行结果和验收报告
../.venv/bin/python -m unittest tests.workflow.process_lab.PromptTests -v
../.venv/bin/python -m unittest tests.workflow.process_lab.ExecuteTests -v
../.venv/bin/python -m unittest tests.workflow.process_lab.VerifyTests -v
# E1 · 只用内存，手写 AgentHarness._turn_id
(cd ../agent-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.TurnIdTests -v)
# E2 · 手写 AgentHarness.run，调试真实引擎与临时数据库
(cd ../agent-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.HarnessRunTests -v)
# E3 · 用 SDK 替身单独调试 EngineAgentExecutor.execute，可先于 E1、E2
../.venv/bin/python -m unittest tests.workflow.executor_lab.AdapterTests -v
# 集成 · 真实 SDK 保存成功后才能核查候选
../.venv/bin/python -m unittest tests.workflow.executor_lab.EngineExecutorTests -v
# 串联 · 从 _process 到真实 engine.run，检查只有回答、没有候选时的结果
../.venv/bin/python -m unittest tests.workflow.executor_lab.ProcessEngineTests -v
```

**第一个断点**放在 `ProcessTests.test_execute_forwards_the_same_work_and_result` 调用 `_process` 的那一行。单步进入，查看 `work.step.kind`。返回后，检查 `_execute` 被调用一次、`_verify` 零次、返回对象身份保持不变。再看 `test_verify_never_starts_another_agent_turn`，调用次数正好相反。

## 什么时候可以从 main 真正跑到验收

选用 `local_v1` 时，[main](../src/agent_workflow/workflow/worker.py) 使用默认工具且没有配置候选读取器和验收器。`--add` 只添加一张卡，调度仍按整个队列顺序进行。真实模型即便回答“已完成”，也可能没有任何可验收提交。以上测试只到 `StepResult` 或各自验证已实现的边界。

后续依次完成以下工作，再用独立练习库测试整条链路。

1. 接入受控工作区和候选读取器，完成 [SQLiteWorkerStore.finish](../src/agent_workflow/workflow/sqlite_worker.py) 的结果提交和下一步入队。补齐续租与失租处理，默认 30 秒的租约可能早于模型调用结束。
2. 注入独立验收器。`SQLiteWorkerStore.__init__` 目前只接受 `EXECUTE`，`_find_candidate` 只放行 `PENDING / EXECUTING`。开放验收时，要把 `VERIFY` 与 `VERIFYING` 配对，覆盖首次领取和过期接管。`claim` 也会复用这段查询。
3. `_claim_one` 现在只接受 `EXECUTING` 快照。以后要按步骤类型核验相应的任务阶段，保留原有版本、持有人、代次、状态和期限检查。验收领取不能重复触发 `CLAIMED`。最后测试第一次调度提交候选、第二次调度验收、验收通过后等待人工批准。
