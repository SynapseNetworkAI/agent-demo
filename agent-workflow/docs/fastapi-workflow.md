# 从看板提交任务到 engine.run

> 本文沿自研 `local_v1` 路径讲解。默认 `ds_v1` 由官方 SDK 执行，见[当前运行路线](next-steps.md)和[部署说明](../README.md)。

[项目首页](../../agent-harness/README.md) · [前端现状](../../agent-web/docs/architecture.md) · [状态机练习](python-agent/02-workflow.md#task05) · [完整离线回放](python-agent/replay.md)

**第一版约定一张卡片对应一个工作流实例，独占一个主 Session。** 看板的 `Task.id` 就是 `run_id`。工作流决定下一步做什么，会话保存 Agent 说过什么。一次用户提交可能引起多轮模型执行，也可能在执行前就中断。

**已接通**　本机单用户看板已经可以提交任务并查询列表、详情和时间线。FastAPI 将带会话编号的任务、步骤和事件一起保存到工作流库，提交成功返回 `202`。没有 Worker 时，任务会停留在 `PENDING`。

**留给你手写**　自研 SDK、租约续期、候选提交、独立验收和交付。下文涉及这些阶段的时序图描述实现目标。审批、远端核对和轮次消息接口目前返回 `501`。本地服务没有多用户认证，保持绑定回环地址。

**卡片停在 PENDING 后读什么？** 从 [PyCharm 单步调试](workflow-worker.md#debug) 跟踪 `main → run_once → _claim_one → next_step → claim → state.transition`。启动 Worker 即可从已有队列领取一步。`--add` 只增加测试数据，常驻轮询留到后续练习。

## 1. 一张任务卡，首轮执行和一次修复

任务 AG-17 要求剩余空间低于 20 GiB 才告警。首版在 20 GiB 仍报警，自动验收失败。Worker 用同一个会话补充失败断言，引擎再运行一次。假设修复后通过，人工也批准了第二版。

| 动作 | 任务状态 | step_id | session_id | turn_id | 保留下来的事实 |
| --- | --- | --- | --- | --- | --- |
| 提交 | PENDING | execute-1 待领取 | s17 | 空 | 已分配会话编号 |
| 生成候选 A | EXECUTING → VERIFYING | execute-1 | s17 | t1 | 第一次提问、工具消息、回答，另有候选 A |
| 独立验收失败 | VERIFYING → EXECUTING | verify-1 | s17 | 空 | 报告 R1 绑定 A，修复余额从 1 变为 0 |
| 依据 R1 修复 | EXECUTING → VERIFYING | execute-2 | s17 | t2 | 第二次提问与工具消息，另有候选 B |
| 独立验收通过 | VERIFYING → WAITING_APPROVAL | verify-2 | s17 | 空 | 报告 R2 只证明 B 通过 |
| 人工批准 B | WAITING_APPROVAL → DELIVERING | 无，审批是用户动作 | s17 | 空 | 决定绑定 B、R2、审批人和版本 |
| 远端核对成功 | DELIVERING → READY | deliver-1 | s17 | 空 | 草稿编号和对应提交，未合并 |

`s17`、`t1`、`A` 是简写。每次调用 [engine.run](../../agent-harness/src/agent_harness/engine.py) 都在内部生成新的 `turn_id`。同一轮可以有多次 `model.decide` 和多组 `call_id`。例如首轮读取和编辑各用一次工具，可得到下列记录。

```text
run_id = 17                            工作流与看板的共同标识
└── session_id = s17                   该任务的主会话
    ├── turn_id = t1                   execute-1
    │   0  user       首轮任务
    │   1  assistant  请求读取文件      call_id = read-1
    │   2  tool       文件内容          call_id = read-1
    │   3  assistant  请求写入候选      call_id = patch-1
    │   4  tool       候选 A 的引用     call_id = patch-1
    │   5  assistant  首轮回答
    └── turn_id = t2                   execute-2
        6  user       附上 R1 的失败断言，请修复候选 A
        7  …          本轮后续消息
```

`position` 在会话内递增。`seq` 在工作流事件内递增，验收或审批也会产生事件。一个 `request_id` 标识一次 HTTP 命令，浏览器重发同一命令复用它。`operation_id` 标识一次远端写入，查结果时沿用。CLI 纯聊天可以只有 Session，没有任务。若以后支持一个任务多条独立实验分支，再引入任务与会话的关联表。

### 在断点里应该看到什么

用临时 SQLite、现有 `SessionManager` 和真实 `engine.run` 做两轮独立调用。两轮之间关闭再打开同一会话。模拟模型每轮依次返回 `Call(read)`、`Call(patch)`、`Answer`，工具也用替身。本次实验省略上下文裁剪和系统前缀，步骤关联由测试数据提供。实测结果如下。

| 执行步骤 | 本轮开始前的 message_count | 三次 decide 看到的消息条数 | 保存后新消息的 position |
| --- | ---: | --- | --- |
| execute-1 | 0 | 1、3、5 | 0～5 |
| execute-2 | 6 | 7、9、11 | 6～11 |

第二轮第一次决策看到 7 条消息，来自前一轮的 6 条加本次提问。之后每次工具调用增加 2 条，最后的回答再增加 1 条。因此这一张任务卡一共对应 **1 个会话、2 个轮次、4 次工具调用、6 次模型决策、12 条消息**。接入滑动窗口或摘要后，`decide` 看到的消息数量可能减少，会话原文的位置仍然连续。

## 2. FastAPI 在哪一层

当前 React 看板需要 HTTP 边界。选 FastAPI 可以直接从 Python 类型生成请求校验和交互文档。FastAPI 和 Worker 共用工作流库。自研 Harness 只在自己的库中保存会话。HTTP 线程只做短读写，尤其不要把大模型调用直接塞进 `POST /api/tasks`。即便浏览器关闭，持久化步骤也应当保留。

```mermaid
flowchart LR
    UI["agent-web 看板"] -->|提交、查询、审批| API["FastAPI 路由与 Pydantic"]
    API --> S["TaskService 应用服务"]
    S --> Store["WorkflowStore"]
    Store <--> DB[("workflow.sqlite3 任务、步骤与事件")]
    W["WorkflowRunner.run_once"] -->|领取与完成| Store
    Store -->|校验事件| ST["transition 纯状态机"]
    W -->|EXECUTE| X["AgentExecutor"]
    X --> K["AgentHarness.run"]
    K --> E["engine.run"]
    E --> C["ContextManager.build"]
    C --> M{"Model.decide"}
    M -->|Call| T["受控工具"]
    T -->|请求与结果追加到 Session| C
    M -->|Answer| E
    E -->|回答文本| K
    K -->|HarnessResult| X
    K <-->|恢复与保存| H[("sessions.sqlite3 会话与消息")]
    W -->|VERIFY| V["Verifier 独立验收"]
    W -->|DELIVER 或 RECONCILE| G["DraftGateway 写入或核对"]
```

| 入口 | 你将在这里手写什么 |
| --- | --- |
| [api/main.py](../src/agent_workflow/api/main.py) | 路由注入本机用户和看板服务，任务提交、列表、详情和事件已接通 |
| [api/schemas.py](../src/agent_workflow/api/schemas.py) | Pydantic 对象描述 JSON。`CreateTask` 管输入，`TaskCard`、`TaskDetail` 管信息展示 |
| [api/service.py](../src/agent_workflow/api/service.py) | [LocalTaskBoard](../src/agent_workflow/api/board.py) 实现 TaskBoard 协议，TaskService 预留后续审批等能力 |
| [workflow/entities.py](../src/agent_workflow/workflow/entities.py) | 冻结的 dataclass 和枚举，用来传递领域数据。这里没有数据库连接或 HTTP 依赖 |
| [workflow/store.py](../src/agent_workflow/workflow/store.py) | `WorkflowStore` 协议与 `Lease`、`RunSnapshot`、`StepResult`。[SQLiteTaskStore](../src/agent_workflow/workflow/sqlite_tasks.py) 已提供任务登记与读取，领取和完成步骤留作练习 |
| [workflow/state.py](../src/agent_workflow/workflow/state.py) | 已有第 05 题。`transition` 根据当前状态、事实事件和预算决定单步迁移 |
| [workflow/runner.py](../src/agent_workflow/workflow/runner.py) | 定义 `WorkflowRunner`、`AgentExecutor`、`Verifier` 与后续交付协议 |
| [workflow/worker.py](../src/agent_workflow/workflow/worker.py) | `PollingWorker` 管外层轮询，`DefaultWorkflowRunner.run_once` 一次处理一步 |
| [workflow/sqlite_worker.py](../src/agent_workflow/workflow/sqlite_worker.py) | 领取与完成分别使用短事务，在事务中核对票据并调用状态机 |
| [workflow/executor.py](../src/agent_workflow/workflow/executor.py) | `EngineAgentExecutor` 调用 SDK，再核对可选候选 |
| [harness/sdk.py](../../agent-harness/src/agent_harness/harness/sdk.py) | `AgentHarness` 组装引擎参数，核对真实轮次，按配置保存会话 |
| [engine.py](../../agent-harness/src/agent_harness/engine.py) | 继续复用 `run` 同步循环。引擎不需要了解卡片、审批或 PR |

`Protocol` 只声明调用方可依赖的方法。你可以先写满足签名的内存测试替身，再写 SQLite 实现。不要实例化协议本身。`dataclass` 负责保存数据，`BaseModel` 在 HTTP 边界校验格式，数据库约束负责最后一层数据关系。

## 3. 从点击提交到第二次 engine.run

```mermaid
sequenceDiagram
    participant UI as 看板
    participant A as FastAPI 与 TaskService
    participant DB as WorkflowStore
    participant W as Worker
    participant E as AgentExecutor 与引擎
    participant V as 独立验收器
    UI->>A: POST /api/tasks，request_id=create-17
    A->>DB: create，写带会话编号的任务、execute-1 和事件
    DB-->>A: 已提交 run_id=17，session_id=s17
    A-->>UI: 202 PENDING
    W->>DB: claim execute-1，首次 CLAIMED
    DB-->>W: Lease
    W->>E: execute，打开 s17，提交首轮目标
    E-->>W: AgentResult，t1 与候选 A
    W->>DB: finish PATCH_READY，登记 verify-1
    W->>DB: claim verify-1
    W->>V: 核对 A
    V-->>W: R1，20 GiB 用例失败
    W->>DB: finish TEST_FAILED，扣一次预算并排入 execute-2
    W->>DB: claim execute-2
    W->>E: 仍打开 s17，补充 R1 中的失败断言
    E-->>W: AgentResult，t2 与候选 B
    W->>DB: finish PATCH_READY，登记 verify-2
    W->>DB: claim verify-2
    W->>V: 核对 B
    V-->>W: R2，通过
    W->>DB: finish VERIFIED，释放租约，等待审批
    UI->>A: GET /api/tasks/17
    A->>DB: get，读取同一版本的任务快照
    A-->>UI: WAITING_APPROVAL、B、R2、version
```

### 执行器如何通过 SDK 复用引擎

[执行器](../src/agent_workflow/workflow/executor.py) 调用一次 `self.harness.run`。第 1 至 4 步由 [SDK](../../agent-harness/src/agent_harness/harness/sdk.py) 管理，第 5 步回到执行器和 Worker，第 6 步属于后续验收。调用时序图见[练习 E](workflow-process.md#harness)。

1. 参考 [run_from_config](../../agent-harness/src/agent_harness/engine.py) 的组装顺序。用统一配置建立工具注册表和模型，传入该任务允许使用的工具。现有默认工具只查询磁盘空间，代码编辑要另做受控工作区。可先用[离线回放](python-agent/replay.md)理解工具如何留下候选。
2. 对照 [SessionManager.open](../../agent-harness/src/agent_harness/session/manager.py) 与 [ContextManager.open](../../agent-harness/src/agent_harness/context/manager.py)。第一轮和修复轮都传 `run.session_id`。持久任务使用 SQLite 且开启 `auto_save`，不能用默认 CLI 示例里固定的会话 ID。
3. 进入上下文后记住 `start = session.message_count`。向引擎传入 `prompt`、`model`、`registry.tools()`、`max_steps`、`timeout`、`session` 和 `context_manager`。当前任务的 `retries_left` 只控制外层修复次数，`max_steps` 才控制本轮决策步数。
4. 引擎返回 `str`。检查 `session.snapshot(start)` 的第一条新增消息为 `user` 且有 `turn_id`，把该编号带回步骤。不要再生成一个 UUID 假装是这次提问的编号。退出 `with` 并确认保存成功后才能向 Worker 报告这轮已保存。
5. 从受控工作区按 `run_id + step_id` 找到候选并核对真实 SHA。即使模型文本说“已完成”，没有候选也应走 `EXECUTION_BLOCKED`。模型收到的上下文可裁剪或摘要，验收仍需查看指定版本的原始证据。
6. 独立验收确定失败才发 `TEST_FAILED`。余额充足时保留当前候选 A 与失败报告 R1 的关联，把最小失败信息交给下一轮。等候选 B 落库后再切换当前指针。余额耗尽则进入 `BLOCKED`。证据缺失先保存 `INCONCLUSIVE` 与错误，暂停调度，当前状态机尚无对应迁移，不要把环境故障当成程序缺陷消耗余额。

**需要留意的崩溃窗口**　会话保存和 `finish` 是两次提交。若在两者之间退出，可能已有 t1 但步骤还没登记它。恢复先查旧步骤的工作区、候选和会话证据。没有可靠关联时暂停人工核实，不能仅凭最后一条消息猜测归属。若要自动恢复这段空隙，下一版可让引擎接受预分配的轮次编号，并在领取时先持久化关联。本次保持引擎签名不变。

## 4. 接口与看板字段

| 方法和路径 | 请求 | 实现成功后的结果 |
| --- | --- | --- |
| `POST /api/tasks` | `CreateTask` | `202 TaskReceipt`，受理后由 Worker 领取 |
| `GET /api/tasks` | `status`、`q`、`offset=0`、`limit=20` | `200 TaskPage`，含 items 和 next_offset |
| `GET /api/tasks/{run_id}` | 任务编号 | `200 TaskDetail`，步骤、差异、报告、交付、可执行动作 |
| `POST /api/tasks/{run_id}/decisions` | `DecideTask` | `200 TaskReceipt`，审批已持久化，拒绝为 CANCELLED |
| `POST /api/tasks/{run_id}/reconcile` | `ReconcileTask` | `202 TaskReceipt`，受理对原操作的核对 |
| `GET /api/tasks/{run_id}/events` | `after_seq=0`、`limit=50` | `200 EventView[]`，序号严格大于游标 |
| `GET /api/tasks/{run_id}/turns/{turn_id}/messages` | 详情中的执行步骤轮次 | `200 MessageView[]`，该轮脱敏消息，按 position 排序 |

`422` 表示格式校验不通过。后续实现时，无权限返回 `403`，目标不存在返回 `404`，版本过期、候选改变、请求编号被不同内容复用返回 `409`。请求编号、操作编号和报告编号使用字母、数字、下划线或连字符。仓库使用预先登记的逻辑别名，实际分支也需由服务端校验。

### 可粘贴到 Swagger 的创建请求

```json
{
  "request_id": "create-17",
  "title": "修复磁盘空间告警阈值误判",
  "criteria": "仅在低于 20 GiB 时告警，覆盖 19、20、21 GiB。",
  "kind": "缺陷修复",
  "priority": "高",
  "agent": "Code Agent",
  "repository": "agent-demo",
  "target_branch": "main"
}
```

预期受理回执如下。后端负责分配任务号与会话号，刷新页面用任务号查询进度。

```json
{"run_id": 17, "session_id": "s17", "status": "PENDING", "version": 1}
```

### 批准与核对是两个不同的动作

审批时从刚读到的详情中取版本、报告和完整 SHA。以下值仅作示例。点击拒绝时换用 `REJECT`，每个新动作都生成新的 `request_id`。

```json
{
  "request_id": "approve-17",
  "expected_version": 9,
  "candidate_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "report_id": "R2",
  "decision": "APPROVE",
  "comment": "已检查三个边界用例"
}
```

若交付时远端响应丢失，等任务进入 `UNKNOWN` 后，读取最新版本与原操作编号提交核对。

```json
{"request_id": "check-17", "expected_version": 12, "operation_id": "op-17"}
```

```mermaid
flowchart TD
    A["WAITING_APPROVAL"] --> B{"权限、版本、SHA、报告都匹配吗"}
    B -->|否| C["拒绝命令，重新读取快照"]
    B -->|是| D{"用户决定"}
    D -->|REJECT| E["CANCELLED"]
    D -->|APPROVE| F["同一事务登记审批、操作、交付步骤和事件"]
    F --> G["DELIVERING，登记 SENDING 后申请草稿"]
    G -->|远端证实匹配| H["READY，保留草稿编号"]
    G -->|响应丢失| I["UNKNOWN"]
    I --> J["按原 operation_id 只读核对"]
    J -->|匹配| H
    J -->|暂时无法确认| I
    J -->|冲突或核对耗尽| K["BLOCKED"]
```

### 前端已如何接入

- [TaskApi 与 PythonTaskApi](../../agent-web/src/data.ts) 通过 Vite 同源代理访问 Python 服务。请求与响应的类型和运行时校验见 [contracts.ts](../../agent-web/src/contracts.ts)。
- [Task 和 TaskDetail](../../agent-web/src/domain.ts) 复用任务编号、状态、角色与动作规则。用户提交表单不能指定任务状态、审批人或会话编号。
- [看板](../../agent-web/src/main.tsx) 每 15 秒重读卡片，[详情弹窗](../../agent-web/src/Dialogs.tsx) 每 8 秒重读详情，事件序号变化后刷新时间线。展示已确认的步骤，不在前端推演工作流。
- 后端尚未开放审批，`allowed_actions` 为空。真正接入后，前端仍需依据用户看到的版本、完整候选 SHA 和报告编号发送命令。凭证与原始模型响应只留在后端。

## 5. SQLite 数据模型

[工作流 SQL](../sql/schema.sql) 管理 8 张任务表。[Harness SQL](../../agent-harness/sql/schema.sql) 管理 3 张会话表。图中任务与会话的虚线表示逻辑关联。创建任务时先分配唯一的 `session_id`，自研 SDK 在第一次成功保存时才创建对应的会话。外部 SDK 使用自己的会话存储。

本地执行结束时，Worker 在任务写事务外调用 `SessionManager.has_saved_turn(session_id, turn_id)`，随后在工作流事务内重新检查会话编号、租约与版本。两个库没有跨库外键，也没有共同的提交点。若消息保存成功后进程退出，应先核对执行凭据，避免重复调用模型或工具。

```mermaid
erDiagram
    sessions |o..o| workflow_runs : "通过 session_id 逻辑关联"
    sessions ||--o{ messages : "按 position 排序"
    sessions ||..o{ context_summaries : "按策略存检查点"
    workflow_runs ||--o{ workflow_steps : "执行与验收"
    workflow_runs ||--o{ workflow_outbox : "事件时间线"
    workflow_steps ||--o| workflow_agent_turns : "外部 SDK 执行凭据"
    workflow_steps ||--o| workflow_candidates : "执行产出"
    workflow_candidates ||--o{ workflow_reports : "指定版本的验收"
    workflow_reports ||--o| workflow_approvals : "通过报告可供审批"
    workflow_approvals ||--o| workflow_operations : "批准后可交付"
```

| 表与实体 | 关键约束与读取方式 |
| --- | --- |
| `workflow_runs` / `WorkflowRun` | `run_id` 为整数主键。`session_id` 是唯一的逻辑标识。`submitted_by + request_id` 防重复提交。当前候选指针开始为空 |
| `workflow_steps` / `WorkflowStep` | 主键为任务号和步骤号。`owner + epoch + lease_until` 表示谁在什么期限内有权提交。只有 EXECUTE 可记录轮次 |
| `workflow_agent_turns` | 外部 SDK 每步一条执行凭据，记录轮次、租约代次、开始和完成状态 |
| `workflow_candidates` / `Candidate` | 每个执行步骤最多产生一个候选。先插入候选，再更新任务当前 SHA。旧候选保留 |
| `workflow_reports` / `VerificationReport` | 报告绑定任务与候选。`checks_json` 对应 `CheckResult` 数组。PASS 至少要有一项，检查项齐全且全通过由验收器确认 |
| `workflow_approvals` / `Approval` | 复合外键要求同任务、同候选、同报告且判定为 PASS。同一候选只记录一个最终决定 |
| `workflow_operations` / `DeliveryOperation` | 必须关联 APPROVE，每个候选至多一次交付。确认时要求远端号、URL、匹配的 SHA，其他远端属性由网关核对 |
| `workflow_outbox` / `OutboxEvent` | 每个任务独立的事件序号，事件与业务变更同事务写入。保留已投递行可供页面回放 |

### 哪些东西必须一起提交

- **创建**　带会话编号的 PENDING 任务、首个待执行步骤、SUBMITTED 事件一起提交。若请求重发，先按提交人和请求编号核对原始输入，避免创建重复任务。
- **领取和完成**　领取事务结束后再运行耗时操作。完成时重新校验持有人、代次、截止时间和任务版本。结果、状态迁移、必要的预算扣减、后续步骤和事件一起提交。超时接管同一步只改变租约代次，修复则另建步骤。首版同任务串行，避免两个执行者同时追加会话。
- **审批**　先检查相同请求是否已经处理，再校验当前版本和报告。用带版本条件的更新控制并发，审批、任务、操作、下一步和事件共用事务。拒绝不建立交付操作。数据库的唯一键不能代替鉴权或 `transition`。
- **远端交付**　先落库写入意图并登记 SENDING，再发出写请求。接管者看到 SENDING 或 UNKNOWN 需要先查远端。SQLite 事务覆盖不了网络调用，不能承诺仅凭唯一索引就可保证远端只执行一次。
- **外键**　[open_database](../src/agent_workflow/database.py) 只打开现有任务库，为每条连接执行 `PRAGMA foreign_keys = ON`。建表、字段校验和完整性检查由[离线初始化脚本](../infra/init_db.py) 负责。若跳过初始化，缺表或缺字段的错误会在第一次使用相关表的业务 SQL 执行时出现。

## 6. 如何开始手写和验证

在 `agent-workflow` 目录执行。建表只在首次或需要补表时离线运行。默认读取 `workflow.database`。

```sh
uv sync --locked --all-packages --all-extras
../.venv/bin/python infra/init_db.py
sqlite3 data/workflow.sqlite3 ".tables"
../.venv/bin/python -m unittest tests.api.test_task_api tests.api.test_task_board tests.workflow.test_workflow_schema -v
../.venv/bin/uvicorn agent_workflow.api.main:app --host 127.0.0.1 --port 8000
```

打开 [Swagger 交互文档](http://127.0.0.1:8000/docs) 或 [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)。创建请求格式正确时会持久化任务并返回 `202`，加上 `"status": "READY"` 应得到 `422`。这两个请求都不会调用真实模型。接口测试见 [test_task_api.py](../tests/api/test_task_api.py)，临时数据库样例见 [test_workflow_schema.py](../tests/workflow/test_workflow_schema.py)。

| 练习顺序 | 先做什么 | 如何证明完成 |
| --- | --- | --- |
| 1 | 验证[第 05 题 transition](../src/agent_workflow/workflow/state.py) | 先跑 `tests.workflow.test_workflow_state.WorkflowStateTests.test_claim`，再跑整组 |
| 2 | 阅读已接通的[任务登记与查询测试](../tests/api/test_task_board.py) | 在临时库重复提交同一表单，只出现一张卡、一个会话编号和一个待执行步骤 |
| 3 | 实现 `claim/finish`，注入固定模型、内存工具和 `AgentExecutor` | 一次领取执行一次引擎，详情能按轮次查到工具对。旧租约不能提交 |
| 4 | 接入独立验收，模拟第一次失败、第二次通过 | 同一个 session 出现 t1、t2，修复余额仅减一次。新候选拒绝旧审批 |
| 5 | 接审批和独立的交付测试环境，验证前端授权操作 | 双击批准只登记一次，模拟响应丢失后核对原草稿。没有明确授权不接真实 PR 写入 |

第 2 步已经接通，可以在[本地看板](http://127.0.0.1:5173/)实际提交任务。接下来建议动手完成第 1 步，再做第 3 步。
