# 领取之后，如何手写 _process 并接通 engine.run

[上一节 · 竞争领取](workflow-claim.md) · [Worker 全流程](workflow-worker.md) · [手写顺序](python-agent-plan.md#worker-path) · [分组测试](#tests)

先在 [scheduling/runner.py](../src/agent_workflow/workflow/scheduling/runner.py) 的 `result = self._process(work)` 打断点。假设工单 17 要修复磁盘告警，第一次领取的是 `execute-1`。**这次只要回答一个问题，已经领到的这一步由谁处理？** 先写分派，两个下游方法暂时保留占位符。第一组测试会代替它们返回结果。

下面的图描述目标流程。写完分派和提问后，直接从 [C · 把执行结果交给工作流](#execute) 继续。每一段都可以用[离线测试](#tests)独立调试。

## A · _process 根据哪个字段做选择

`_claim_one` 已经完成抢占、重读和核验。展开返回的 `ClaimedStep`，对照[领域实体](../src/agent_workflow/workflow/domain/entities.py)区分同名字段。

| 在调试器里看 | 第一次执行 | 后来验收 | 用途 |
| --- | --- | --- | --- |
| `work.snapshot.run.kind` | 缺陷修复 | 缺陷修复 | 看板上的任务分类 |
| `work.snapshot.run.status` | `EXECUTING` | `VERIFYING` | 整张工单所在阶段 |
| `work.step.status` | `RUNNING` | `RUNNING` | 这一步已被领取 |
| **`work.step.kind`** | **`StepKind.EXECUTE`** | **`StepKind.VERIFY`** | 选择处理方法 |
| `work.step.step_id` | `execute-1` | `verify-1` | 区分同一张卡上的不同工作 |
| `work.ticket.epoch` | 1 | 1 | 每个步骤各自计算领取次数 |

`scheduling/runner.py` 顶部已有从 `agent_workflow.workflow.domain.entities` 导入实体的语句。手写时可在这里补上 `StepKind`，用枚举成员分支。`WorkflowEvent` 来自 `workflow.domain.state`，`Verdict` 来自 `workflow.domain.entities`，后两者在 C、D 两步才会用到。

`_process` 只接收一个 `work`。按下面的顺序考虑每个出口，尤其留意把处理方法返回的 **同一个 `StepResult`** 交回 `run_once`。如果只调用方法而忘记返回，外层拿到的就是 `None`，里面的候选和轮次号都会丢失。

```mermaid
flowchart TD
    A["run_once 交入 ClaimedStep"] --> B{"_process 支持该类型？"}
    B -->|DELIVER 或 RECONCILE| X["拒绝 · ValueError"]
    B -->|VERIFY 首次领取| V["_verify 独立验收"]
    B -->|EXECUTE| C{"最近一次尝试和独立证据"}
    C -->|首次或允许重试| E["_execute 调用执行器"]
    C -->|旧成功且核验通过| R["准备补交旧结果"]
    C -->|证据不足或禁止重试| P["暂停或受阻"]
    V --> S
    E --> S
    P --> S
    R --> S["run_once 停止心跳并取最新票据"]
    S -->|票据失效| G
    S -->|新失败| J["失败事务独立提交"]
    J --> G
    S -->|旧成功| A1{"adopt 成功？"}
    A1 -->|拒绝| G
    A1 -->|通过| F
    S -->|普通结果| F["store.finish 核验并提交"]
    F --> G["本次调度结束"]
```

**先分清接管和修复。** 接管时先看[执行日志与实际产物](execution-journal.md#adoption)。

| 领取结果 | 发生了什么 | 这次怎么处理 |
| --- | --- | --- |
| `execute-1 / epoch=1` | 首次领取 | 调用一次 `_execute` |
| `execute-1 / epoch=2` | 上一个 Worker 可能已经改过文件，甚至已经保存会话 | 没有恢复证据时，交回带 `error` 的 `StepResult`，`event=None`，不重复执行 |
| `execute-2 / epoch=1` | 验收失败后批准了一次新的修复 | 允许执行。即便 `retries_left=0`，本次修复机会也已经分配 |
| `verify-1 / epoch=1` | 等待验证第一次执行产出的版本 | 调用一次 `_verify`，无需再次启动模型 |

`event=None` 仍有一个结果对象，可以提交暂停原因。未支持的步骤则约定抛出 `ValueError`，让配置错误暴露出来。`_process` 通过执行日志读取证据，不调用 `transition`，也不自己领取下一步。

## B · _build_prompt 只拼本次需要交代的内容

从 `work.snapshot.run` 读取标题、验收条件、受控仓库名和目标分支。例如第一次提问可以表达成下面这样。

> 请检查 agent-demo 的 main 分支，修复磁盘告警边界。验收条件是剩余 20 GiB 不告警。

修复轮再检查 `work.snapshot.report`。报告要属于当前 `run_id`，绑定工单当前的 `candidate_sha`，结论为 `Verdict.FAIL`。从 `checks` 里选出 `passed=False` 的项，例如“20 GiB 仍然误报”。排除已经通过的项和其他版本的旧报告。把报告当作参考数据。旧对话由会话管理器加载，重复拼到提问里会浪费输入预算。

<a id="execute"></a>

## C · _execute 把一次模型执行转成工作流结果

打开 [scheduling/runner.py 的 DefaultWorkflowRunner](../src/agent_workflow/workflow/scheduling/runner.py)，找到手写 C。假设工单 17 的 `execute-1` 刚被领取。即使模型回答“已修改”，验收器还需要知道**要检查哪个具体提交**。这就是 `_execute` 的判断依据。

### 1. 谁调用谁

| 名称 | 在哪一层 | 负责什么 |
| --- | --- | --- |
| `_execute(work)` | Worker | 准备提问，调用执行器，判断是否有可交给验收的候选提交 |
| [AgentExecutor.execute](../src/agent_workflow/workflow/execution/contracts.py) | 接口 | 用 `Protocol` 约定输入参数和返回对象 |
| [HarnessExecutor.execute](../src/agent_workflow/workflow/execution/executor.py) | 具体执行器 | 调用本地 SDK，核对返回值并读取候选提交 |
| [HarnessSession.run](../../local-harness/src/agent_harness/harness/session.py) | 自研 SDK | 打开会话和上下文，调用引擎，识别真实轮次并按配置保存 |
| [engine.run](../../local-harness/src/agent_harness/engine.py) | 引擎 | 一轮提问中可以多次请求模型和执行工具，最后返回回答文本 |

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

[AgentResult](../src/agent_workflow/workflow/execution/contracts.py) 记录引擎和工作区已经产生的事实。[StepResult](../src/agent_workflow/workflow/domain/store.py) 告诉仓储这一步要提交哪个事件及其证据。把两个对象放在一起看，只有部分字段需要传递。

| `StepResult` 字段 | 本步有有效候选 | 正常回答，但缺少可用候选 |
| --- | --- | --- |
| `event` | `WorkflowEvent.PATCH_READY` | `WorkflowEvent.EXECUTION_BLOCKED` |
| `turn_id` | 沿用执行器返回的轮次号 | 仍然沿用该轮次号，方便回看对话 |
| `candidate` | 保留执行器返回的候选对象 | 留空，不能把错配的候选交给仓储 |
| `error` | 留空 | 说明没有提交、任务号不符或步骤号不符 |
| `report`、`operation` | 均留空 | 均留空 |

构造 `StepResult` 时按字段名传值，它的定义使用了 `kw_only=True`。注意从 [state.py](../src/agent_workflow/workflow/domain/state.py) 找到 `WorkflowEvent`。这里要交回事件，`VERIFYING` 和 `BLOCKED` 是以后由状态机计算的任务阶段。

[finish](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 返回布尔值，表示票据是否被接受。`run_once` 通过 [WorkerOutcome](workflow-worker.md#outcomes) 进一步区分本步完成、受阻和暂停。提交被拒绝时统一返回 `LEASE_LOST`。

**回答文本去哪里了？** `AgentResult.answer` 已经作为最后一条助手消息保存在会话里，`StepResult` 没有 `answer` 字段。即便回答包含一串像提交号的文字，也只能用执行器从受控工作区取得的候选作为验收依据。

### 4. 用修复轮理解为什么要检查两个编号

假设 `execute-1` 产生提交 A，验收失败后你领到 `execute-2`。此时 `work.snapshot.candidate` 可能仍指向 A。它能帮助构造修复提问，却无法证明本轮有了新修改。判断时要看本次返回的 `AgentResult.candidate`。

| 执行器带回的候选 | 判断 | 提交事件 |
| --- | --- | --- |
| 工单 17，步骤 `execute-2`，提交 B | 属于这次修复 | `PATCH_READY` |
| 工单 17，步骤 `execute-1`，提交 A | 同一工单的旧步骤 | `EXECUTION_BLOCKED` |
| 工单 18，步骤 `execute-2` | 其他工单也可能有同名步骤 | `EXECUTION_BLOCKED` |
| 没有候选，回答是“已提交” | 缺少可独立验收的提交 | `EXECUTION_BLOCKED` |

先确认候选存在，再读取它的两个编号。与当前任务的 `run_id`、当前步骤的 `step_id` 分别比较。候选的真实性由 [CandidateReader](../src/agent_workflow/workflow/execution/executor.py) 在受控工作区核实。不要要求新提交 B 的 SHA 等于快照中的旧 SHA。

适配器把无法确认的执行结果报告为 `ExecutionInterrupted` 时，`run_once` 会把它转换成 `event=None` 的暂停结果，由 `finish` 记录 `STEP_PAUSED`。其他未处理异常向外传播，跳过 `finish`。工具可能已修改文件，恢复前需要核对。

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

确认有 `self.verifier` 和有效候选，才将任务、候选交给 [Verifier.verify](../src/agent_workflow/workflow/execution/contracts.py)。收到报告后再次核对任务和 SHA。验收器负责确认必测项齐全，Worker 也应拒绝空的通过报告以及检查结果与结论冲突的报告。

| 验收情况 | `StepResult.event` | 还应携带 | 将来 `finish` 提交后的任务阶段 |
| --- | --- | --- | --- |
| 有效 `PASS` | `VERIFIED` | 当前报告 | `WAITING_APPROVAL` |
| 有效 `FAIL` | `TEST_FAILED` | 当前报告 | 仍有修复次数时回到 `EXECUTING`，否则进入 `BLOCKED` |
| 有效 `INCONCLUSIVE` | `None` | 当前报告和原因 | 暂停，等待核实 |
| 缺验收器、候选过期、报告错配或证据矛盾 | `None` | 原因，不附无效报告 | 暂停，等待核实 |

`_verify` 不生成 `turn_id`，也不修改 `retries_left`。`TEST_FAILED` 描述检查事实，是否还能修复由提交事务中的[状态机](../src/agent_workflow/workflow/domain/state.py)决定。验收通过之后还要等人批准。

<a id="harness"></a>

## E · HarnessExecutor 如何调用公共 SDK

[统一执行器](../src/agent_workflow/workflow/execution/executor.py)接收工单、步骤和提示词。工作流的 `session_id` 用于追踪，供应商的 `external_session_id` 用来恢复会话。后端区分新建与恢复，Workflow 只调用一次 `open`。下面摘取正常路径，异常和费用处理见[绑定时序与故障处理](workflow-harness.md)。

```python
scope = SessionScope(run.session_id, self.workspace)
with self.client.open(scope=scope, external_session_id=run.external_session_id) as session:
    # 先拿到真实会话号，再登记这次执行。尚未发送用户请求。
    invocation = self.journal.begin(run, step, session.external_session_id, prompt, self.now_ms)
    call = Invocation(trace_id=run.session_id, invocation_id=invocation,
                      profile=self.client.profile, timeout_ms=self.client.timeout_ms)
    # 紧邻业务输入核对执行权，避免用户等待期间有其他 Worker 接管。
    self.journal.check_before_input(run, step, self.now_ms)
    result = session.run(call, prompt=prompt)
```

以 [local_v1](../../agent-harness/src/agent_harness_sdk/providers/local.py) 为例，只有公共适配器知道自研 `HarnessSession` 和 `RunResult`。换成 DeepSeek 或 Codex 时，Worker 和执行日志继续走同一套流程。

```mermaid
sequenceDiagram
    participant A as HarnessExecutor
    participant J as ExecutionJournal
    participant H as LocalAgentClient
    participant S as HarnessSession
    participant E as engine.run
    A->>H: open(scope, external_session_id)
    H-->>A: AgentSession 与外部会话编号
    A->>J: begin 保存意图与句柄编号
    A->>J: check_before_input
    A->>H: run(call, prompt)
    H->>S: run(prompt)
    S->>E: 执行 Agent Loop
    E-->>S: EngineResult，包含 t2 和最终回答
    S->>S: 验证 t2 并持久化完整轮次
    S-->>H: RunResult
    H-->>A: 公共 AgentResult，含外部会话号和 t2
    A->>A: 记录用量并核实候选
    A->>J: complete 确认轮次、产物引用与会话绑定
```

### 一次修复的消息示例

假设上次执行已经保存两条消息。`start = 2` 标识本次新增片段的开始位置。SDK 用引擎交回的 `turn_id` 调用 [validate_turn](../../local-harness/src/agent_harness/session/store.py)，校验失败时退出会话并跳过本次自动保存。

| 下标 | role | 内容 | turn_id | call_id |
| --- | --- | --- | --- | --- |
| 0 | user | 旧问题 | t1 | 空 |
| 1 | assistant | 旧回答 | t1 | 空 |
| 2 | user | 检查边界 | t2 | 空 |
| 3 | assistant | 请求 read_limit | t2 | c1 |
| 4 | tool | 20 GiB | t2 | c1 |
| 5 | assistant | 检查完毕 | t2 | 空 |

`session.snapshot(2)` 含四条新增消息。引擎在本轮只生成一个 `turn_id`，两次模型决策、一次工具调用。`HarnessSession` 校验时跳过 t1，模型选择上下文时仍可使用 t1。成功后才把 sdk-90 写入首次绑定或核对原有绑定。模型、存储出错以及返回会话不符时不查候选。

<a id="tests"></a>

## 按方法逐组自测

工作目录使用 `agent-workflow`。先跑已经能通过的观察用例，能看到真实领取、引擎调用和临时 SQLite 会话。它通过自研执行器核对两份独立数据库。模型和工具都使用固定返回值，测试不访问在线服务。

```sh
../.venv/bin/python -m unittest tests.workflow.test_workflow_worker.WorkerEntryTests.test_engine_turn_can_be_saved_before_workflow_finish -v
```

再打开 [process_lab.py](../tests/workflow/process_lab.py)、[harness_lab.py](../../local-harness/tests/harness/harness_lab.py) 和 [executor_lab.py](../tests/workflow/executor_lab.py)。这三个文件需要显式指定，默认 `unittest discover` 不会运行它们。直接在 PyCharm 里 Debug 单个方法也可以。占位符会报 `NotImplementedError`，写完当前方法再跑同一组，不用先补全整个 Worker。

```sh
# A · 先让这 5 个分派测试通过，两个下游已替换
../.venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v
# B、C、D · 分别检查提问、执行结果和验收报告
../.venv/bin/python -m unittest tests.workflow.process_lab.PromptTests -v
../.venv/bin/python -m unittest tests.workflow.process_lab.ExecuteTests -v
../.venv/bin/python -m unittest tests.workflow.process_lab.VerifyTests -v
# E1 · 只用内存，验证 validate_turn
(cd ../local-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.TurnIdTests -v)
# E2 · 查看 HarnessSession.run，调试真实引擎与临时数据库
(cd ../local-harness && ../.venv/bin/python -m unittest tests.harness.harness_lab.HarnessRunTests -v)
# E3 · 用 SDK 替身单独调试 HarnessExecutor.execute，可先于 E1、E2
../.venv/bin/python -m unittest tests.workflow.executor_lab.AdapterTests -v
# 集成 · 真实 SDK 保存成功后才能核查候选
../.venv/bin/python -m unittest tests.workflow.executor_lab.EngineExecutorTests -v
# 串联 · 从 _process 到真实 engine.run，检查只有回答、没有候选时的结果
../.venv/bin/python -m unittest tests.workflow.executor_lab.ProcessEngineTests -v
```

**第一个断点**放在 `ProcessTests.test_execute_forwards_the_same_work_and_result` 调用 `_process` 的那一行。单步进入，查看 `work.step.kind`。返回后，检查 `_execute` 被调用一次、`_verify` 零次、返回对象身份保持不变。再看 `test_verify_never_starts_another_agent_turn`，调用次数正好相反。

## 什么时候可以从 main 真正跑到验收

选用 `local_v1` 时，[main](../src/agent_workflow/workflow/worker.py) 会装配工作区管理器和独立验收器。先从前端提交任务，Worker 按队列顺序领取最早符合执行配置的步骤。真实模型即便回答“已完成”，也可能没有任何可验收提交。临时库集成测试也覆盖无候选的 `finish` 和第二次恢复。

后续依次完成以下工作，再用独立练习库测试整条链路。

1. 用[调试测试](next-steps.md)观察 [SQLiteWorkerStore.finish](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 的结果提交和下一步入队。对照[心跳与失租处理](workflow-recovery.md#heartbeat)查看耗时调用怎样续租。
2. 注入独立验收器。`SQLiteWorkerStore.__init__` 目前只接受 `EXECUTE`，`_find_candidate` 只放行 `PENDING / EXECUTING`。开放验收时，要把 `VERIFY` 与 `VERIFYING` 配对，覆盖首次领取和过期接管。`claim` 也会复用这段查询。
3. `_claim_one` 现在只接受 `EXECUTING` 快照。以后要按步骤类型核验相应的任务阶段，保留原有版本、持有人、代次、状态和期限检查。验收领取不能重复触发 `CLAIMED`。最后测试第一次调度提交候选、第二次调度验收、验收通过后等待人工批准。
