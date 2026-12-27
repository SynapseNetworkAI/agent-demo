# 从看板到 Agent Loop · 跟着一张任务卡读懂 Worker 和状态机

[项目首页](../../agent-harness/README.md) · [状态流转图](python-agent/02-workflow.md#task05) · [第 06 题领取练习](workflow-claim.md) · [Worker 详细设计](workflow-worker.md)

> 本文示例以 `local_v1` 的自研循环为主。默认的 `ds_v1` 请先参阅[真实 SDK 调试](next-steps.md)。

> **登记和领取相互独立。** FastAPI 接收表单并写入队列。[worker.main](workflow-worker.md#debug) 从整个队列选择符合条件的步骤。Worker 启动时只读取已有队列，空队列直接退出。领取时由仓储调用 `state.transition` 计算首次领取后的任务阶段。

假设用户提交工单 DISK-17，要求修复磁盘告警的边界条件。剩余空间恰好为 20 GiB 时不应告警。测试通过、用户批准后，创建一份草稿 PR。下面一直跟踪这张卡，示例用 `17` 表示任务编号，`s17` 表示主会话。

## 1. 点击提交以后，程序走到了哪里？

```mermaid
flowchart TD
    UI["看板提交表单"] --> API["入口一 · FastAPI<br/>POST /api/tasks"]
    API --> Board["LocalTaskBoard.submit"]
    Board --> Create["SQLiteTaskStore.create"]
    Create --> DB[("SQLite<br/>任务 17 和步骤 execute-1")]
    Board -->|提交成功| Reply["返回 202 和任务编号<br/>这次 HTTP 请求结束"]
    Start["入口二 · worker.main"] --> Runner["run_once"]
    Runner --> Claim["_claim_one"]
    Claim --> Store["next_step 只读候选"]
    DB -->|队列数据| Store
    Store --> Tx["claim 写事务复查"]
    Tx -->|首次领取| State["state.transition"]
    State --> Commit["提交任务、步骤和事件"]
    Tx -->|修复或接管| Commit
    Commit --> Get["get 重读并核验租约"]
    Get -->|租约有效| Work["_process · 按步骤分派"]
    Work -->|EXECUTE| Engine["EngineAgentExecutor<br/>通过 SDK 调用 engine.run"]
    Work -.->|VERIFY| Check["Verifier 独立验收"]
```

**实线表示当前能跟踪的调用，虚线表示后续练习。** 单独运行 FastAPI 只会登记卡片。直接运行 `worker.py` 且参数留空会持续轮询。用 `./infra/start.sh worker` 可以只领取一步。排在前面且配置匹配的任务优先。

### 入口一 · 一次 HTTP 请求登记工作

| 顺序 | 打开源码，找到方法 | 观察什么 |
| --- | --- | --- |
| 1 | [api/main.py · get_board、submit_task](../src/agent_workflow/api/main.py#L50) | `get_board` 使用配置中的数据库路径创建看板服务。`submit_task` 接收 `CreateTask`，把提交人和命令交给服务 |
| 2 | [api/board.py · LocalTaskBoard.submit](../src/agent_workflow/api/board.py#L23) | 核对目标仓库，把提交内容转为任务定义，调用 `store.create` |
| 3 | [workflow/persistence/sqlite_tasks.py · SQLiteTaskStore.create](../src/agent_workflow/workflow/persistence/sqlite_tasks.py#L57) | 检查重复提交。新请求在一个短事务里写入下表的三条记录 |
| 4 | [api/schemas.py · TaskReceipt](../src/agent_workflow/api/schemas.py) | 看板拿到 `run_id`、`session_id`、`status`、`version`，后续凭任务编号查询详情和时间线 |

| 表 | 首次创建后的示例 | 此时还缺什么 |
| --- | --- | --- |
| `workflow_runs` | `run_id=17, session_id=s17, status=PENDING, version=1, retries_left=1` | 没有候选代码 |
| `workflow_steps` | `(17, execute-1), kind=EXECUTE, status=PENDING, epoch=0` | 没有持有人、租约或 `turn_id` |
| `workflow_outbox` | `seq=1, event_type=SUBMITTED, run_version=1` | 只有提交记录，还没有领取记录 |

第一次提交时由 [schema.sql](../sql/schema.sql) 的默认值设置任务和步骤的初始状态。`SUBMITTED` 用于展示时间线，不传给 `transition`。HTTP 202 表示服务端已接受这张任务卡。

### 入口二 · Worker 主动找工作

用模块模式单步启动 [worker.py](../src/agent_workflow/workflow/worker.py)，在 `runner.run_once("worker-01")` 打断点。步入 `_claim_one`，比较 `next_step` 返回的步骤、`claim` 返回的租约和 `get` 重读的快照。三者对应同一个 `run_id`，这个编号由队列顺序决定。具体操作见[六个断点](workflow-worker.md#debug)。

下面展示常驻宿主的调用树。当前 `worker.main()` 初始化后直接调用 `run_once`。常驻宿主可以调用 `run_forever`，由它控制调度节奏。

```text
宿主初始化执行器
└── PollingWorker.run_forever(stop)       空闲时等待，有进展就继续
    └── DefaultWorkflowRunner.run_once(worker_id)   一次最多处理一个步骤
        ├── _claim_one()
        │   ├── store.next_step()          返回候选 WorkflowStep
        │   ├── health.ensure_ready()      有候选时检查，失败抛异常
        │   ├── store.claim()              返回租约 Lease，竞争失败则停止
        │   └── store.get()                领取提交后，重读快照并核对票据
        ├── _process()                     在写事务外处理，长任务需要续租
        │   ├── EXECUTE → _execute() → EngineAgentExecutor.execute() → HarnessSession.run() → engine.run()
        │   └── VERIFY  → _verify()  → Verifier.verify()
        └── store.finish()                 保存本步结果，必要时登记下一步
```

没有候选、竞争失败或失去执行权时，分别返回 `IDLE`、`CLAIM_CONFLICT` 或 `LEASE_LOST`。只有实际提交后才返回 `COMPLETED`、`BLOCKED` 或 `PAUSED`。检查和基础设施故障走[异常路径](workflow-worker.md#outcomes)。首版只开放 `EXECUTE`，等验收器接好后再开放 `VERIFY`。

<a id="state-and-step"></a>

## 2. 为什么任务和步骤都有 status？

拿首次领取后的同一张卡做对照。

| 想问的问题 | 对应的对象或字段 | 工单 17 的答案 |
| --- | --- | --- |
| 整张任务卡在哪个阶段？ | [WorkflowRun.status](../src/agent_workflow/workflow/domain/entities.py) → `WorkflowState` | `EXECUTING` |
| 这一步要做什么？ | `WorkflowStep.kind` → `StepKind` | `EXECUTE` |
| 这一步执行到哪里了？ | `WorkflowStep.status` → `StepStatus` | `RUNNING` |
| 刚刚确认了什么事实？ | [WorkflowEvent](../src/agent_workflow/workflow/domain/state.py#L53) | `CLAIMED`，首次领取成功 |
| 哪个 Worker 有权提交结果？ | [Lease](../src/agent_workflow/workflow/domain/store.py#L18) | `owner=A, epoch=1, run_version=2`，且未到期 |

**三个容易混淆的词可以连成一句话。** 任务 17 正处于 `EXECUTING` 阶段，Worker A 正在做 `EXECUTE` 类型的工作，步骤 `execute-1` 的状态为 `RUNNING`。

假设验收失败，系统允许修复。此时任务再次进入 `EXECUTING`，新步骤 `execute-2` 仍在排队，状态是 `PENDING`。如果你只查 `workflow_runs.status = PENDING`，就永远找不到这次修复。

## 3. SQLiteWorkerStore 在哪里用到 transition？

[SQLiteWorkerStore](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 继承 [SQLiteTaskStore](../src/agent_workflow/workflow/persistence/sqlite_tasks.py)，复用数据库路径、`_transaction` 和 `get`。两者共用同一套 [实体定义](../src/agent_workflow/workflow/domain/entities.py)。`transition` 只收状态、事件和修复余额，既不持有仓储对象，也不执行 SQL。

| Worker 调用 | 对整张卡的影响 | 是否需要 `transition` |
| --- | --- | --- |
| `next_step` | 读取任务阶段、步骤类型和租约，挑一个候选 | 否 |
| `claim` | 登记租约，更新任务版本，写时间线 | 仅首次领取时传 `CLAIMED`。接管过期步骤、领取修复或验收步骤时保留原阶段 |
| `get` | 取领取后的任务及步骤快照 | 否 |
| `renew` | 延长当前步骤的有效期，保持原代次与任务版本 | 否 |
| `finish` | 核验证据，结束当前步骤，按需登记下一步 | 收到有效业务事件时调用。`event=None` 表示暂停，不能假装测试失败 |

### 跟踪第一次领取和第一次完成

下面是接通后的目标时序。图中略去了续租和冲突分支，假设 A 拿到租约、执行成功并提交了有效候选 A。

```mermaid
sequenceDiagram
    participant R as Runner
    participant S as SQLiteWorkerStore
    participant D as SQLite
    participant T as transition
    participant E as 引擎执行器
    R->>S: next_step
    S->>D: 查询可执行步骤
    D-->>S: 任务 17，execute-1
    S-->>R: WorkflowStep，尚未领取
    R->>S: claim
    rect rgb(235, 242, 253)
        Note over S,T: 短事务 A · 首次领取
        S->>D: 取得写权限，重读任务和步骤，检查能否领取
        S->>T: PENDING + CLAIMED
        T-->>S: EXECUTING
        S->>D: 保存任务、租约和事件，提交
    end
    S-->>R: Lease，epoch 1，版本 2
    R->>S: get 并核对快照与票据
    S-->>R: RunSnapshot
    R->>E: 在事务外执行 execute-1
    E-->>R: AgentResult，包含回答、轮次和候选
    R->>S: finish，提交 StepResult
    rect rgb(235, 249, 241)
        Note over S,T: 短事务 B · 提交结果
        S->>D: 重新检查租约、版本和候选证据
        S->>T: EXECUTING + PATCH_READY
        T-->>S: VERIFYING
        S->>D: 保存候选，结束 execute-1，登记 verify-1 和事件，提交
    end
    S-->>R: True，本步已提交
```

**两个事务之间只靠已提交的租约衔接。** 不要持有 SQLite 写锁等待模型或工具。A、B 可以都读到同一个候选。只有领取事务成功提交后，持有人才拿到有效票据。后续提交还要重新核对持有人、代次、任务版本和期限。失败分支见[两个 Worker 竞争同一步](workflow-claim.md)。

### engine.run 在哪一层？

[EngineAgentExecutor.execute](../src/agent_workflow/workflow/execution/executor.py) 首次让 SDK 创建会话，后续只用 `external_session_id` 恢复。`s17` 是 Workflow 的追踪号，示例里的 SDK 句柄编号为 `sdk-90`。按[执行时序](workflow-process.md#harness)跟到 `session.run(prompt)`，从这里开始才会进入引擎。这里有两层循环。


| 循环 | 每次处理的单位 | 什么时候结束这一次？ |
| --- | --- | --- |
| Worker 外层 | 一个工作流步骤，例如 `execute-1` | 提交结果、没有可做的工作或失去执行权 |
| Agent 内层 | 一次模型决策 | `Call` 触发工具执行并追加历史，继续请求模型。`Answer` 结束本轮，超时或步数耗尽则中断 |

`engine.run` 返回 `EngineResult`。SDK 用结果中的 `turn_id` 校验新增消息并按配置保存会话，执行器再核对当前步骤产生的候选。模型即使回答“已经修好”，没有有效候选也不能触发 `PATCH_READY`。此时应走 `EXECUTION_BLOCKED → BLOCKED`。验收步骤检查具体候选和测试报告，不生成新的模型轮次。

<a id="trace"></a>

## 4. 推演任务 17 的完整生命周期

假设首次验收失败，允许修复一次，第二次验收通过。下表是目标行为，审批和远端交付尚未接通。表中 `A`、`B` 代表两次不同的候选代码版本。

| 谁做了什么 | 交给状态机的事件 | 任务阶段 | 步骤和证据 |
| --- | --- | --- | --- |
| API 创建工单 | 无，时间线记录 SUBMITTED | PENDING | `execute-1` 等待领取，只分配主会话编号 |
| Worker 首次领取 | CLAIMED | EXECUTING | `execute-1` 进入 RUNNING |
| 引擎完成首轮，执行器核实候选，仓储提交 | PATCH_READY | VERIFYING | 保存候选 A 和轮次 t1，安排 `verify-1` |
| Worker 领取验收步骤 | 无 | VERIFYING | `verify-1` 进入 RUNNING |
| 验收器发现 20 GiB 仍然告警，仓储提交 | TEST_FAILED | EXECUTING | 保存失败报告，余额 1 → 0，安排 `execute-2` |
| Worker 领取修复步骤 | 无 | EXECUTING | `execute-2` 进入 RUNNING，恢复 SDK 会话 sdk-90 |
| 引擎完成修复，执行器核实新候选，仓储提交 | PATCH_READY | VERIFYING | 保存候选 B 和轮次 t2，安排 `verify-2` |
| Worker 领取第二次验收 | 无 | VERIFYING | `verify-2` 检查 B，不能沿用 A 的报告 |
| 验收通过，仓储提交 | VERIFIED | WAITING_APPROVAL | 保存 B 的报告，释放 Worker，等待用户 |
| 用户批准与报告匹配的版本 B | APPROVED | DELIVERING | 登记交付操作和 `deliver-1` |
| 交付执行者领取并核对远端草稿 | REMOTE_CONFIRMED | READY | 记录草稿编号和实际提交，尚未合并 |

这个例子共有 **1 张任务卡、1 个主会话、5 个工作步骤、2 个 Agent 轮次**。每轮可以请求模型多次，每次本地工具调用另有 `call_id`。若创建草稿的响应丢失，应由 `WRITE_UNCERTAIN` 进入 `UNKNOWN`，先核对原操作。全部分支见[第 05 题状态图](python-agent/02-workflow.md#task05)。

<a id="offline"></a>

## 5. 离线实验 · 为什么算出了 EXECUTING，刷新却仍是 PENDING？

在 `agent-workflow/` 下运行整段命令。实验通过 FastAPI 的进程内测试客户端提交任务，只把数据库路径换成临时文件。随后单独调用状态机推演领取。这里没有执行 `claim`、调用模型或修改开发库。

```sh
PYTHONPATH=src ../.venv/bin/python -B - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path
from agent_workflow.api.schemas import CreateTask, TaskReceipt
from agent_workflow.workflow import WorkflowEvent, WorkflowState, transition
from agent_workflow.workflow.persistence.sqlite_tasks import SQLiteTaskStore
from tests.sqlite_fixture import prepare_database

with TemporaryDirectory() as temp:
    path = Path(temp) / "board.sqlite3"
    prepare_database(path)
    command = CreateTask(
        request_id="disk-17", title="修复磁盘告警边界",
        criteria="剩余空间恰好为 20 GiB 时不告警",
        kind="缺陷修复", priority="中", agent="Code Agent",
        repository="agent-demo", target_branch="main",
    )

    # 用真实路由提交到临时库。退出 with 后恢复应用的依赖配置。
    with patch.dict(app.dependency_overrides, {database_path: lambda: path}):
        with TestClient(app) as client:
            response = client.post("/api/tasks", json=command.model_dump(mode="json"))
            assert response.status_code == 202, response.text
            receipt = TaskReceipt.model_validate(response.json())

    # 模拟另一个进程打开同一文件。使用回执里的真实主键，不假设编号恰好是 17。
    store = SQLiteTaskStore(path)
    before = store.get(receipt.run_id)
    assert before is not None
    run, step = before.run, before.steps[0]
    print("提交后", run.status, step.step_id, step.kind, step.status)

    # 只在内存推演首次领取。这个函数不知道数据库在哪里，也没有给谁发放租约。
    predicted = transition(run.status, WorkflowEvent.CLAIMED, retries_left=run.retries_left)
    print("状态机计算", predicted)
    assert predicted is WorkflowState.EXECUTING

    # 重读数据库。还没执行领取事务，任务版本、步骤持有人和事件序号都不应变化。
    after = store.get(receipt.run_id)
    assert after is not None and after == before
    print("重读数据库", after.run.status, after.run.version, after.steps[0].owner, after.last_seq)
PY
```

预期输出如下。

```text
提交后 PENDING execute-1 EXECUTE PENDING
状态机计算 EXECUTING
重读数据库 PENDING 1 None 1
```

最后一行依次是任务阶段、任务版本、步骤持有人和最后一条事件的序号。以后写好 `claim` 后，在同样的位置观察第一次成功领取。预期任务阶段变成 `EXECUTING`，版本变成 2，步骤有了持有人，时间线多了一条领取记录。

<a id="next-step"></a>

## 6. 对照实际查询复习 next_step

**区分只读查询和领取写入。** 当任务 17 刚提交时，连续查询两次都能返回 `execute-1`，数据库仍与第 5 节最后一行相同。只有第一次领取提交时，才持久化状态机的计算结果。

| 写查询时先问自己 | 对应检查 |
| --- | --- |
| 方法要返回哪一行？ | 以 `workflow_steps` 为主表，按 `run_id` 关联 `workflow_runs`。只取步骤字段，避免两个同名的 `status` 混在一起 |
| `supported_kinds` 与哪个字段比较？ | 与步骤的 `kind` 比较，例如 `EXECUTE`。任务阶段另用 `WorkflowState` 过滤 |
| 为什么 `IN ?` 会报错？ | 集合占位符要有括号，每个值对应一个占位符。两个值的形式为 `IN (?, ?)`。只生成占位符，值单独绑定，不能把整个元组绑定给一个问号 |
| 哪些步骤能进入队列？ | 当前支持的类型和阶段下，选择待执行或已到期的原步骤。若同任务另有 RUNNING 步骤，不能先开新步骤 |
| 如何稳定地挑一条？ | 先过滤，再按步骤的 `created_at`、`run_id`、`step_id` 升序取第一条。降序会让新任务排在旧任务前面 |
| 拿到结果以后呢？ | 空结果返回 `None`。有结果时复用 [sqlite_tasks._step](../src/agent_workflow/workflow/persistence/sqlite_tasks.py#L34)，将 `kind` 和 `status` 还原成对应枚举，返回 `WorkflowStep` |

先跑[空队列用例](workflow-worker.md#worker-tests)，再运行 [test_two_workers_can_read_the_same_step_without_claiming_it](../tests/workflow/test_workflow_lease.py)，在 `next_step` 查询前后打断点，观察两次读取和最后一次 `get`。

```sh
PYTHONPATH=src ../.venv/bin/python -B -m unittest tests.workflow.test_workflow_lease.NextStepTests.test_two_workers_can_read_the_same_step_without_claiming_it -v
```

对照[领取讲义](workflow-claim.md)验证两个 Worker 竞争时只有一人获得有效租约。回到 `_claim_one` 核对新快照，再按[学习计划](python-agent-plan.md#worker-path)接通执行、提交和轮询。
