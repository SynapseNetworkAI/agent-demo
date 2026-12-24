# 第二天 · 让任务在进程中断后继续

[四天计划](../python-agent-plan.md) · [上一天，模型循环](01-runtime.md) · [下一天，安全交付](03-delivery.md)

**今天先写一个函数。** 给它“当前状态、刚发生的事件、剩余修复次数”，返回下一状态。先跑通题 05 的四个测试。等你能在纸上推导每条边，再加 SQLite。

| 用时 | 任务 | 交付 |
| --- | --- | --- |
| 60 分钟 | 05 画图，手写纯状态迁移 | 四个基础断言和一个非法迁移测试 |
| 60 分钟 | 复现外部写入成功、本地无记录 | 说明两个事务之间的空隙 |
| 90 分钟 | 06 写领取与完成，模拟两个 Worker | 旧 Worker 完成更新返回失败 |
| 45 分钟 | 07 审批和待发送事件一起提交 | 回滚与重复点击用例 |
| 45 分钟 | 重启进程，复盘故障 | 讲清哪些步骤可以重试 |

<a id="task05"></a>

## 05 · 用状态机包住已有的 run

在 [engine.py](../../src/agent_core/engine.py) 外层加一个工作流。`run()` 在 `EXECUTING` 里生成候选。`Answer` 是本轮可展示的文本。工作流依据工具保存的候选、验收器报告和外部交付记录决定是否前进。

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> EXECUTING: CLAIMED
    EXECUTING --> VERIFYING: PATCH_READY
    EXECUTING --> BLOCKED: EXECUTION_BLOCKED
    VERIFYING --> EXECUTING: TEST_FAILED 且有修复次数
    VERIFYING --> BLOCKED: TEST_FAILED 且次数用完
    VERIFYING --> WAITING_APPROVAL: VERIFIED
    WAITING_APPROVAL --> DELIVERING: APPROVED
    WAITING_APPROVAL --> CANCELLED: REJECTED
    DELIVERING --> UNKNOWN: WRITE_UNCERTAIN
    DELIVERING --> READY: REMOTE_CONFIRMED
    UNKNOWN --> READY: REMOTE_CONFIRMED
    UNKNOWN --> BLOCKED: RECONCILIATION_FAILED
    READY --> [*]
    CANCELLED --> [*]
```

`BLOCKED` 等待人工处理，先不做自动恢复。`UNKNOWN` 表示请求可能已经生效，此时仅允许核对。`READY` 代表有匹配的草稿供人评审，合并不在本练习范围内。

### 第一小时具体怎么写

1. **先读预期**。打开 [test_workflow_state.py](../../tests/test_workflow_state.py) 的 `test_claim`，用下面的命令单独运行。骨架阶段会抛出 `NotImplementedError`。
2. **找到手写位置**。[state.py](../../src/agent_core/workflow/state.py) 已用 Python 3.11 的 `StrEnum` 定义 `WorkflowState` 和 `WorkflowEvent`。两个枚举都可以和字符串一起使用。只需手写文件末尾的 `transition(state: str, event: str, *, retries_left: int) -> str`。
3. **先写最短路径**。只处理 `PENDING + CLAIMED`。第一条测试通过后，再沿图增加分支。未知状态、未知事件、非法迁移或负预算抛 `ValueError`。纯函数不查数据库、不请求模型、不执行工具。
4. **谁消耗预算？** 由调用方在保存 `VERIFYING → EXECUTING` 的同一事务内递减一次。传入 `retries_left=1` 表示本次可以修复一次。重复事件不能再扣。模型的 `max_steps` 仍只限制单次 `run()`。

在 `agent-core/` 目录先运行第 05 题的领取用例，再跑整组。下面的四个测试是入门示例，项目中已提供完整测试文件。部分测试用 `subTest` 检查多组输入，因此骨架阶段错误数可能多于测试方法数。

```sh
PYTHONPATH=src .venv/bin/python -B -m unittest tests.test_workflow_state.WorkflowStateTests.test_claim -v
PYTHONPATH=src .venv/bin/python -B -m unittest tests.test_workflow_state -v
```

```python
import unittest

from agent_core.workflow.state import transition


class WorkflowStateTests(unittest.TestCase):
    def test_claim(self):
        self.assertEqual(transition("PENDING", "CLAIMED", retries_left=1), "EXECUTING")

    def test_patch_still_needs_verification(self):
        self.assertEqual(transition("EXECUTING", "PATCH_READY", retries_left=1), "VERIFYING")

    def test_repair_budget(self):
        for left, expected in [(1, "EXECUTING"), (0, "BLOCKED")]:
            with self.subTest(left=left):
                self.assertEqual(transition("VERIFYING", "TEST_FAILED",
                                            retries_left=left), expected)

    def test_timeout_cannot_restart_delivery(self):
        state = transition("DELIVERING", "WRITE_UNCERTAIN", retries_left=1)
        self.assertEqual(state, "UNKNOWN")
        # 超时之后即便还有重试预算，也不能直接再创建一份 PR。
        with self.assertRaises(ValueError):
            transition(state, "APPROVED", retries_left=1)
```

第五个用例 `test_ready_cannot_be_reclaimed` 检查终态能否被重新领取。再看两个进入 `BLOCKED` 的事件。`EXECUTION_BLOCKED` 表示缺少候选或执行受阻，`RECONCILIATION_FAILED` 表示远端核对冲突或核对次数耗尽。修复预算耗尽也会进入 `BLOCKED`，对应图中的 `TEST_FAILED` 分支。

**事件来自哪里？** `PATCH_READY` 只能由读取到有效候选的执行器产生。只有验收组件能产生 `VERIFIED`。审批组件核对审批人和版本后才产生 `APPROVED`。模型返回同名字符串时不触发状态迁移。

### 先在当前项目复现一次故障

这段命令**现在就能运行**。它把一次可写工具放进测试映射，故意展示仅靠会话保存的局限。真正的草稿交付将挪到外层。列表代表远端，SQLite 仅保存会话。

```sh
PYTHONPATH=src .venv/bin/python -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from agent_core.config import SessionConfig
from agent_core.contracts import Call
from agent_core.engine import run
from agent_core.session import SessionManager
from tests.sqlite_fixture import prepare_database

remote = []

def write_draft():
    remote.append("draft-17")              # 模拟远端先成功
    raise TimeoutError("模拟响应丢失")       # 客户端没拿到结果

model = Mock()
model.decide.return_value = Call("c1", "write_draft", "{}")
with TemporaryDirectory() as root:
    db = Path(root) / "fault.sqlite3"
    prepare_database(db)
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

预期看到 `['user', 'assistant']` 和 `模拟远端写入 1 恢复消息 0`。异常从 `with` 传出，[SessionManager.open](../../src/agent_core/session/manager.py) 跳过正常保存逻辑。即使改为每条消息都保存，也只能证明工具请求曾被提议。要判断写入结果，需要外层预先记录操作标识，并能查询远端。

## 06 · 两个 Worker，谁还能提交结果？

先照着 [SQLiteSessionStore.save_turn](../../src/agent_core/session/sqllite/store.py) 看短事务，再看 [SummaryStore.save](../../src/agent_core/session/summary_store.py) 如何拒绝过期写入。对照 [WorkerStore 协议](../../src/agent_core/workflow/store.py)，在 [SQLiteWorkerStore](../../src/agent_core/workflow/sqlite_worker.py) 中手写领取、续租与完成。计时由测试传入整数，实际接口的 `now` 与 `ttl` 使用毫秒，下表按秒演示，不使用 `sleep`。

先用 [Worker 手写指南](../workflow-worker.md) 中的 execute-1 推演一次并发领取。下面把同一种租约机制应用到后续交付练习，第一版执行器暂不领取交付步骤。

| 时刻 | 动作 | 预期 |
| --- | --- | --- |
| t=0 | A 领取 `run-17 / deliver`，租期 30 秒 | 票据 `epoch=7`，到期点 30。测试预置上次 epoch 为 6 |
| t=5 | A 记录操作意图，远端建好草稿，响应丢失 | A 暂停，操作结果未确认 |
| t=29 | B 申请接管 | 拒绝，A 的租约仍有效 |
| t=31 | B 接管同一步骤 | `epoch=8`。发现已有写入意图，先核对外部结果 |
| t=35 | B 找到匹配的 `draft-17` 并完成 | 写入 1 行 |
| t=40 | A 苏醒，用旧票据提交 | 更新 0 行，停止 |

**约定两个方法**。`claim(run_id, step_id, worker, *, now, ttl)` 返回票据或 `None`。`finish(ticket, *, now, result)` 返回 `bool`。票据可用冻结的 dataclass 表示，包含任务、步骤、持有人和代次。

- 领取时同时检查可领取状态、过期时间与原代次。授予时递增 `epoch`。约定 `now >= lease_until` 已过期，补一条 t=30 的边界测试。
- 完成更新必须同时匹配任务、步骤、执行中状态、当前持有人、代次和未过期条件。以受影响行数判断成功。工作流状态与步骤租约状态分开存。
- 事务只包住数据库检查和更新。不要持有写锁等待模型、远端查询或人工决定。模拟时共用一条时间轴，接入多机再统一时间来源。
- `epoch` 能拒绝本地旧写入。若 A 仍能独自调用外部平台，就可能重复创建。交付入口还要核对当前执行权、业务操作标识以及远端已有记录。

**测试目标**　用同一个临时 SQLite 文件、两条独立连接跑 `tests/test_workflow_lease.py`。两个 Worker 争抢同一步只能有一个赢家，不同任务可各自领取，同一任务首版按顺序处理。先按上表顺序执行，再用 `threading.Barrier` 同时发起领取，每个线程自己打开连接。参考[已有并发测试](../../tests/test_turn_store.py)。

## 07 · 审批与 Outbox

用户批准的是 `run-17` 的候选 `v1`。把允许交付的决定与一条“待投递事件”放进同一个 SQLite 事务。后者也叫事务发件箱（Outbox），由独立消费者提交之后再读取。

| 已定义的表 | 主要字段 | 用它回答什么 |
| --- | --- | --- |
| `workflow_runs` | `run_id` 主键、`session_id`、状态、候选版本、修复余额、行版本 | 重启后从哪一步继续？ |
| `workflow_steps` | `(run_id, step_id)` 主键、步骤状态、owner、epoch、lease_until | 现在谁拥有执行权？ |
| `workflow_candidates` | 任务、执行步骤、完整提交 SHA、来源分支和差异引用 | 当前在验收哪次修改？ |
| `workflow_reports` | 任务、候选、报告编号、检查项、结论和证据引用 | 验收器实际检查了什么？ |
| `workflow_approvals` | 任务、候选版本、审批人、决定、请求 ID，每个任务版本只接受一个最终决定 | 两个审批人意见相反怎么办？ |
| `workflow_outbox` | 唯一事件 ID、任务、版本、类型、投递状态 | 提交后进程崩溃，事件还在吗？ |
| `workflow_operations` | 唯一 `operation_id`、任务与候选版本、状态、远端编号 | 被中断的操作是否已经生效？ |

沿用统一的 [sql/schema.sql](../../sql/schema.sql) 离线建表方式。以上表已定义，具体业务事务待手写。参考[临时库约束测试](../../tests/test_workflow_schema.py) 和[看板接入指南](../fastapi-workflow.md)。现有 `messages` 和 `context_summaries` 的结构无需调整。

**先写三个失败用例**，放在拟新增的 `tests/test_workflow_approval.py`。

1. 相同请求重复批准，第二次读取第一次结果，只留一条交付事件。两个不同的决定竞争时，只有一方能从 `WAITING_APPROVAL` 更新成功。
2. 在更新状态后、写入 Outbox 前注入异常，确认状态仍为 `WAITING_APPROVAL`，审批和事件都未提交。
3. 消费者读到同一事件两次，始终沿用同一 `operation_id`。若上次结果未知，第二次只能去核对。Outbox 本身无法保证外部操作只执行一次。

**一天结束时的自测**　关掉所有连接，只给自己 `run_id`。能否找回候选 v1、上次授权、未确认操作和新的执行代次？如果还需要模型回忆上一次做了什么，说明恢复所需的事实仍缺记录。

[下一天，写恢复入口并核对草稿](03-delivery.md)
