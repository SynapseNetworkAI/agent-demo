# 第二天 · 让任务在进程中断后继续

[四天计划](../python-agent-plan.md) · [上一天，模型循环](01-runtime.md) · [第 05 题状态图](#task05) · [第 06 题领取任务](#task06) · [下一天，安全交付](03-delivery.md)

**进度**　05、06 已实现，07 已接通自动授权和事务落库。调试 [Worker](../../src/agent_workflow/workflow/worker.py) 时，先看任务怎样被选中，再回到 `claim` 与 `transition` 确认执行权和阶段变化。

| 用时 | 任务 | 交付 |
| --- | --- | --- |
| 60 分钟 | 05 画图，手写纯状态迁移 | 四个基础断言和一个非法迁移测试 |
| 60 分钟 | 复现外部写入成功、本地无记录 | 说明两个事务之间的空隙 |
| 90 分钟 | 06 从 `main` 单步跟进查询与领取 | 先验证空队列和竞争失败，再用双连接验证唯一持有人 |
| 45 分钟 | 07 审批和待发送事件一起提交 | 回滚与重复点击用例 |
| 45 分钟 | 重启进程，复盘故障 | 讲清哪些步骤可以重试 |

<a id="task05"></a>

## 05 · 用状态机包住已有的 run

在 [engine.py](../../../local-harness/src/agent_harness/engine.py) 外层加一个工作流。`run()` 在 `EXECUTING` 里生成候选。`Answer` 是本轮可展示的文本。工作流依据工具保存的候选、验收器报告和外部交付记录决定是否前进。

**读图方法**　方框是 `WorkflowState`，箭头上的英文是 `WorkflowEvent`。每条带事件的箭头对应一次 `transition` 调用。创建任务时由数据库给出初始状态 `PENDING`，首次领取才会触发 `CLAIMED`。

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> EXECUTING: CLAIMED 首次领取
    EXECUTING --> EXECUTING: CODE_READY 开发完成后排队写测试
    EXECUTING --> VERIFYING: PATCH_READY 写测试或修复完成
    EXECUTING --> BLOCKED: EXECUTION_BLOCKED<br/>执行受阻
    VERIFYING --> EXECUTING: TEST_FAILED 仍可修复
    VERIFYING --> BLOCKED: TEST_FAILED 次数用完
    VERIFYING --> DELIVERING: VERIFIED 自动授权
    VERIFYING --> BLOCKED: STAGE_FAILED 无法验收
    DELIVERING --> BLOCKED: STAGE_FAILED 交付受阻
    BLOCKED --> EXECUTING: MANUAL_RETRY 核实后重排
    DELIVERING --> UNKNOWN: WRITE_UNCERTAIN<br/>写入结果未知
    DELIVERING --> READY: REMOTE_CONFIRMED<br/>确认草稿
    UNKNOWN --> READY: REMOTE_CONFIRMED<br/>核对成功
    UNKNOWN --> BLOCKED: RECONCILIATION_FAILED<br/>核对失败
    READY --> [*]
```

`BLOCKED` 等待人工处理，先不做自动恢复。`UNKNOWN` 表示请求可能已经生效，此时仅允许核对。`READY` 代表有匹配的草稿供人评审，合并不在本练习范围内。

### 第一小时如何读懂枚举状态机

打开 [state.py](../../src/agent_workflow/workflow/domain/state.py) 和 [test_claim](../../tests/workflow/test_workflow_state.py)，先推导第一次领取。即使剩余修复次数为零，任务也能开始第一次执行。

```python
from agent_workflow.workflow import WorkflowEvent, WorkflowState, transition

# 模拟从 SQLite 读到的状态字段。实际项目在 sqlite_tasks._run 中完成这次转换。
state = WorkflowState("PENDING")
next_state = transition(state, WorkflowEvent.CLAIMED, retries_left=0)
assert next_state is WorkflowState.EXECUTING

# 业务层继续传递枚举。准备写回数据库时再取出字符串。
assert next_state.value == "EXECUTING"
```

1. **确认输入类型**。`WorkflowState` 和 `WorkflowEvent` 都继承 `StrEnum`，成员和同值字符串能比较相等。类型注解不会在运行时自动校验，因此 `transition` 在查表前检查两个枚举类型。传入普通字符串、无效预算或非法迁移都会抛出 `ValueError`。
2. **查固定路径**。`_TRANSITIONS` 用 `(state, event)` 元组作为字典键，值是目标 `WorkflowState`。例如 `APPROVED` 只有在 `WAITING_APPROVAL` 时才有效。表中没有的组合不能跳过验收或重启终态任务。
3. **判断修复预算**。只有 `VERIFYING + TEST_FAILED` 需要看余额。还有修复机会时返回 `EXECUTING`，用完时返回 `BLOCKED`。`transition` 只计算结果，不查数据库、不请求模型、不执行工具。
4. **保存决定**。调用方在保存 `VERIFYING → EXECUTING` 的同一事务内递减一次修复余额。重复事件不能再扣。模型的 `max_steps` 仍只限制单次 `run()`。

在 `agent-workflow/` 目录先运行第 05 题的领取用例，再跑整组。下方示例用 `assertIs` 检查返回值确实是枚举成员，避免普通字符串通过相等性断言。

```sh
PYTHONPATH=src ../.venv/bin/python -B -m unittest tests.workflow.test_workflow_state.WorkflowStateTests.test_claim -v
PYTHONPATH=src ../.venv/bin/python -B -m unittest tests.workflow.test_workflow_state -v
```

```python
import unittest

from agent_workflow.workflow import WorkflowEvent, WorkflowState, transition


class WorkflowStateTests(unittest.TestCase):
    def test_claim(self):
        state = transition(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=0)
        self.assertIs(state, WorkflowState.EXECUTING)

    def test_patch_still_needs_verification(self):
        state = transition(WorkflowState.EXECUTING, WorkflowEvent.PATCH_READY, retries_left=1)
        self.assertIs(state, WorkflowState.VERIFYING)

    def test_repair_budget(self):
        for left, expected in [(1, WorkflowState.EXECUTING), (0, WorkflowState.BLOCKED)]:
            with self.subTest(left=left):
                state = transition(WorkflowState.VERIFYING, WorkflowEvent.TEST_FAILED, retries_left=left)
                self.assertIs(state, expected)

    def test_timeout_cannot_restart_delivery(self):
        state = transition(WorkflowState.DELIVERING, WorkflowEvent.WRITE_UNCERTAIN, retries_left=1)
        self.assertIs(state, WorkflowState.UNKNOWN)
        # 超时之后即便还有重试预算，也不能直接再创建一份 PR。
        with self.assertRaises(ValueError):
            transition(state, WorkflowEvent.APPROVED, retries_left=1)
```

第五个用例 `test_ready_cannot_be_reclaimed` 检查终态能否被重新领取。再看两个进入 `BLOCKED` 的事件。`EXECUTION_BLOCKED` 表示缺少候选或执行受阻，`RECONCILIATION_FAILED` 表示远端核对冲突或核对次数耗尽。修复预算耗尽也会进入 `BLOCKED`，对应图中的 `TEST_FAILED` 分支。

**事件来自哪里？** 执行器拿到可信候选后提出 `PATCH_READY`。[finish](../../src/agent_workflow/workflow/persistence/sqlite_worker.py) 在首次开发完成时转为 `CODE_READY`，调度测试 Agent。只有独立验收组件可以产生 `VERIFIED`，通过后直接进入 `DELIVERING`。人工审批是第 07 题保留的扩展，模型回答不能触发授权。

### 先在当前项目复现一次故障

这段命令**现在就能运行**。它把一次可写工具放进测试映射，故意展示仅靠会话保存的局限。真正的草稿交付将挪到外层。列表代表远端，SQLite 仅保存会话。

```sh
PYTHONPATH=src ../.venv/bin/python -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from agent_harness.config import SessionConfig
from agent_harness.contracts import Call
from agent_harness.engine import run
from agent_harness.session import SessionManager
from tests.config_fixture import prepare_session_database

remote = []

def write_draft():
    remote.append("draft-17")              # 模拟远端先成功
    raise TimeoutError("模拟响应丢失")       # 客户端没拿到结果

model = Mock()
model.decide.return_value = Call("c1", "write_draft", "{}")
with TemporaryDirectory() as root:
    db = Path(root) / "fault.sqlite3"
    prepare_session_database(db)
    sessions = SessionManager(SessionConfig("sqlite", db, True))
    try:
        with sessions.open("study-17") as session:
            run("模拟提交草稿", model, {"write_draft": write_draft}, session=session)
    except TimeoutError as exc:
        print(exc, [m.role for m in session.snapshot()])
    with sessions.open("study-17") as restored:
        print("模拟远端写入", len(remote), "恢复消息", restored.message_count)
        assert len(remote) == 1 and restored.message_count == 0
        model.decide.assert_called_once()
PY
```

预期看到 `['user', 'assistant']` 和 `模拟远端写入 1 恢复消息 0`。异常从 `with` 传出，[SessionManager.open](../../../local-harness/src/agent_harness/session/manager.py) 跳过正常保存逻辑。即使改为每条消息都保存，也只能证明工具请求曾被提议。要判断写入结果，需要外层预先记录操作标识，并能查询远端。

<a id="task06"></a>

## 06 · 两个 Worker，谁能领取，谁还能提交结果？

**先跟程序走一遍。** 按 [PyCharm 调试指南](../workflow-worker.md#debug) 从队列中领取一步，在 `_claim_one` 中观察 `step` 和 `ticket`，回到 `run_once` 看 `work`。先在看板创建任务，确认 FastAPI 和 Worker 使用同一个工作流库。`--database` 只覆盖 Worker 的数据库路径。

**观察领取前检查。** 先用 [执行器健康检查](../workflow-harness.md#health) 的 `--check` 模式观察 `initialize → health_check → close`。回到普通模式，让[离线测试](../../tests/workflow/test_health.py)中的执行器检查失败。确认 `claim` 没有执行，说明为什么不能把这次失败计入 `attempt_no`。用 [权限测试](../../tests/workflow/test_harness.py) 核对两种会话路径都只提交一次业务输入。

**再跟进事务。** 步入 [SQLiteWorkerStore](../../src/agent_workflow/workflow/persistence/sqlite_worker.py) 的 `claim`，观察 `state.transition` 计算下一状态，再看事务如何保存它。用[临时库实验](../workflow-walkthrough.md#offline)区分状态计算和写入，再做[双连接竞争实验](../workflow-claim.md)。

```mermaid
flowchart TD
    A["看板提交任务 17"] --> B["SQLite 保存 PENDING 任务和 execute-1"]
    M["worker.main → initialize"] --> R["run_once → _claim_one"]
    R --> C["next_step 只读查询"]
    B -->|候选数据| C
    C -->|无候选| D["IDLE"]
    C -->|找到候选| Ready{"健康检查通过或已关闭？"}
    Ready -->|否| HealthError["抛出 ExecutorUnavailableError"]
    Ready -->|是| E["claim 在写事务内复查"]
    E -->|已被领取或已不符合条件| Conflict["CLAIM_CONFLICT"]
    E -->|符合首次领取条件| F["任务进入 EXECUTING<br/>步骤进入 RUNNING<br/>写入租约和领取事件"]
    E -->|接管已过期的 RUNNING| F2["保留任务阶段，更新持有人与租约<br/>增加 epoch 和任务版本，记录接管"]
    F -->|提交成功| G["返回 Lease<br/>重读并核对快照"]
    F2 -->|提交成功| G
    F2 -->|写入失败| H
    F -->|写入失败| H["整批回滚，不执行任务"]
    G -->|票据有效| I{"启动心跳，核查历史与产物"}
    I -->|首次或安全重试| J["事务外调用执行器"]
    I -->|不确定或次数耗尽| K["准备暂停或受阻"]
    I -->|已核实的旧成功| Adopt{"停止心跳，adopt 通过吗"}
    Adopt -->|通过| S
    Adopt -->|拒绝| Lost
    J -->|普通结果| Stop["停止心跳"]
    K --> Stop
    Stop --> S["finish 重新校验票据并尝试提交"]
    J -->|已登记的失败| Fail["停止心跳，提交失败事务"]
    Fail -->|拒绝| Lost
    Fail -->|已提交| Done["RETRY_SCHEDULED、BLOCKED 或 PAUSED"]
    G -->|票据失效| Lost["LEASE_LOST"]
    G -->|身份矛盾或步骤丢失| DataError["抛出 WorkflowDataError"]
    S -->|提交被拒绝| Lost
    S -->|已提交| Outcome["COMPLETED、BLOCKED 或 PAUSED"]
```

阅读[WorkerOutcome 的七种结果](../workflow-worker.md#outcomes)。这里的 `EXECUTING` 是任务阶段，`RUNNING` 是步骤状态。两个 Worker 都可以查到同一候选，只有成功提交领取事务的一方获得执行权。上图展示当前首次执行和过期接管两条路径。现在 [renew](../workflow-recovery.md#renew) 已通过单测，可对照[心跳时序图](../workflow-recovery.md#heartbeat)和[分组测试](../workflow-recovery.md#heartbeat-tests)调试已接入的 `LeaseHeartbeat`。

### 接着手写执行日志

1. 从 [ExecutionJournal.latest](../execution-journal.md#latest) 开始。用 `LatestTests` 观察接管后如何读到上一代的凭据。
2. 对照 [503、429 和 401 三组回放](../execution-journal.md#harness-replay)，提取终态并构造失败对象。用 `FailureTests` 验证[失败事务](../execution-journal.md#failure-transaction)的暂停、阻塞和延迟重排。
3. 依据[恢复决策图](../execution-journal.md#decisions)判断能否重做，验证[到期领取](../execution-journal.md#retry-queue)与[再次登记](../execution-journal.md#retry-begin)，再从 Worker 跟到[旧成功采纳](../execution-journal.md#adoption)。具体命令按[七步学习计划](../execution-journal.md#journal-path)执行。

**面试自测**　同一个 `session.run` 内出现两次 HTTP 请求时，`attempt_no` 是否增加？若旧 Worker 已经创建草稿 PR 但没收到响应，新 Worker 应当先核实什么？

### 进阶推演 · 过期后谁能提交

下面把同一种租约机制应用到后续交付练习。第一版只领取 `EXECUTE`，暂不领取交付步骤。实际接口的 `now` 和 `ttl` 使用毫秒，下表按相对秒数演示。测试传入整数，无需 `sleep`。

| 时刻 | 动作 | 预期 |
| --- | --- | --- |
| t=0 | A 领取 `run-17 / deliver`，租期 30 秒 | 票据 `epoch=7`，到期点 30。测试预置上次 epoch 为 6 |
| t=5 | A 记录操作意图，远端建好草稿，响应丢失 | A 暂停，操作结果未确认 |
| t=29 | B 申请接管 | 拒绝，A 的租约仍有效 |
| t=31 | B 接管同一步骤 | `epoch=8`。发现已有写入意图，先核对外部结果 |
| t=35 | B 找到匹配的 `draft-17` 并完成 | 写入 1 行 |
| t=40 | A 苏醒，用旧票据提交 | 更新 0 行，停止 |

[WorkerStore 协议](../../src/agent_workflow/workflow/domain/store.py) 已定义 `Lease`。`claim(run_id, step_id, worker, *, now, ttl)` 返回票据或 `None`。`finish(ticket, *, now, result)` 返回 `bool`。票据包含任务、步骤、持有人、代次、截止时间和领取后的任务版本。

- 领取时同时检查可领取状态、过期时间与原代次。授予时递增 `epoch`。当 `now >= lease_until` 时 A 不可续租，B 可以竞争领取。若 A 在 t=29 续租 30 秒，B 到 t=59 才可以接管。
- 完成更新必须同时匹配任务、步骤、执行中状态、当前持有人、代次、任务版本和未过期条件。以受影响行数判断成功。工作流状态与步骤租约状态分开存。
- 事务只包住数据库检查和更新。不要持有写锁等待模型、远端查询或人工决定。模拟时共用一条时间轴，接入多机再统一时间来源。
- `epoch` 能拒绝本地旧写入。若 A 仍能独自调用外部平台，就可能重复创建。交付入口还要核对当前执行权、业务操作标识以及远端已有记录。

**测试目标**　先复习[领取测试](../../tests/workflow/test_workflow_lease.py)，再单独调试 [RenewTests](../../tests/workflow/renew_lab.py)。用同一个临时库和两个独立连接，通过 `threading.Barrier` 同时放行 A 的续租和 B 的接管。两种顺序各自能留下哪一张有效票据？对照[并发时序图](../workflow-recovery.md#takeover)解释为什么不会有两个赢家。

<a id="task07"></a>

## 07 · 审批与 Outbox

**现行主流程**　[独立验证完成后](../../src/agent_workflow/workflow/persistence/completion.py)，通过的报告触发自动授权、登记交付操作和排队 `DELIVER`，授权绑定同一份验收报告与候选提交。见[当前交付设计](../automated-development.md)。

**扩展练习**　下面保留人工审批的并发题。假设用户批准的是 `run-17` 的候选 `v1`，把授权决定和待投递事件放进同一事务，交给独立消费者读取，练习 Outbox 去重。日常自动流程无需等待人工点击。

| 已定义的表 | 主要字段 | 用它回答什么 |
| --- | --- | --- |
| `workflow_runs` | `run_id` 主键、Workflow 的 `session_id`、SDK 的 `external_session_id`、状态、候选版本、修复余额、行版本 | 重启后从哪一步继续？ |
| `workflow_steps` | `(run_id, step_id)` 主键、步骤状态、owner、epoch、lease_until | 现在谁拥有执行权？ |
| `workflow_candidates` | 任务、执行步骤、完整提交 SHA、来源分支和差异引用 | 当前在验收哪次修改？ |
| `workflow_reports` | 任务、候选、报告编号、检查项、结论和证据引用 | 验收器实际检查了什么？ |
| `workflow_approvals` | 任务、候选版本、审批人、决定、请求 ID，每个任务版本只接受一个最终决定 | 两个审批人意见相反怎么办？ |
| `workflow_outbox` | 唯一事件 ID、任务、版本、类型、投递状态 | 提交后进程崩溃，事件还在吗？ |
| `workflow_operations` | 唯一 `operation_id`、任务与候选版本、状态、远端编号 | 被中断的操作是否已经生效？ |

采用工作流自己的 [sql/schema.sql](../../sql/schema.sql) 离线建表方式。以上表已定义，具体业务事务待手写。参考[临时库约束测试](../../tests/workflow/test_workflow_schema.py) 和[看板接入指南](../fastapi-workflow.md)。现有 `messages` 和 `context_summaries` 的结构无需调整。

**先写三个失败用例**，放在拟新增的 `tests/workflow/test_workflow_approval.py`。

1. 相同请求重复批准，第二次读取第一次结果，只留一条交付事件。两个不同的决定竞争时，只有一方能从 `WAITING_APPROVAL` 更新成功。
2. 在更新状态后、写入 Outbox 前注入异常，确认状态仍为 `WAITING_APPROVAL`，审批和事件都未提交。
3. 消费者读到同一事件两次，始终沿用同一 `operation_id`。若上次结果未知，第二次只能去核对。Outbox 本身无法保证外部操作只执行一次。

**一天结束时的自测**　关掉所有连接，只给自己 `run_id`。能否找回候选 v1、上次授权、未确认操作和新的执行代次？如果还需要模型回忆上一次做了什么，说明恢复所需的事实仍缺记录。

[下一天，写恢复入口并核对草稿](03-delivery.md)
