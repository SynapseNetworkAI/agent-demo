# 从看板提交任务到 engine.run

> 本文沿自研 `local_v1` 路径讲解。默认 `ds_v1` 由官方 SDK 执行，见[当前运行路线](next-steps.md)和[部署说明](../README.md)。

[项目首页](../../local-harness/README.md) · [前端现状](../../agent-workflow-web/docs/architecture.md) · [状态机练习](python-agent/02-workflow.md#task05) · [完整离线回放](python-agent/replay.md)

**第一版约定一张卡片对应一个工作流实例，独占一个主 Session。** 看板的 `Task.id` 就是 `run_id`。工作流决定下一步做什么，会话保存 Agent 说过什么。一次用户提交可能引起多轮模型执行，也可能在执行前就中断。

**已接通**　本机单用户看板已经可以提交任务、查询列表、详情和时间线，以及[手动重试已核实的失败步骤](execution-journal.md#manual-retry)。FastAPI 将带会话编号的任务、步骤和事件一起保存到工作流库，提交成功返回 `202`。没有 Worker 时，任务会停留在 `PENDING`。

**新版自动交付**　当前实现见[独立工作区、验收与创建草稿 PR](automated-development.md)。下文保留自研 SDK 与人工审批的分步练习。当前默认流程独立创建开发、写测试和修复会话，由 Worker 自动核对 PR，未开放的人工接口不在必经路径。

**卡片停在 PENDING 后读什么？** 从 [PyCharm 单步调试](workflow-worker.md#debug) 跟踪 `main → run_once → _claim_one → next_step → claim → state.transition`。在看板提交后启动 Worker，从已有队列领取一步。用 `./infra/start.sh worker --watch` 持续轮询。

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

`s17`、`t1`、`A` 是简写。每次调用 [engine.run](../../local-harness/src/agent_harness/engine.py) 都在内部生成新的 `turn_id`。同一轮可以有多次 `model.decide` 和多组 `call_id`。例如首轮读取和编辑各用一次工具，可得到下列记录。

```text
run_id = 17                            工作流与看板的共同标识
└── session_id = s17                   Workflow 的逻辑会话
    └── external_session_id = sdk-90   首轮完成后绑定的 SDK 会话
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
    UI["agent-workflow-web 看板"] -->|提交、查询、审批| API["FastAPI 路由与 Pydantic"]
    API --> S["LocalTaskBoard 应用服务"]
    S --> Store["SQLiteTaskStore"]
    Store <--> DB[("workflow.sqlite3 任务、步骤与事件")]
    W["WorkflowRunner.run_once"] -->|领取与完成| Store
    Store -->|校验事件| ST["transition 纯状态机"]
    W -->|EXECUTE| X["AgentExecutor"]
    X -->|首次创建或按外部 ID 恢复| K["HarnessSession.run"]
    X --> J["ExecutionJournal 记录调用与绑定"]
    J <--> DB
    K --> E["engine.run"]
    E --> C["ContextManager.build"]
    C --> M{"Model.decide"}
    M -->|Call| T["受控工具"]
    T -->|请求与结果追加到 Session| C
    M -->|Answer| E
    E -->|EngineResult| K
    K -->|RunResult| X
    K <-->|恢复与保存| H[("sessions.sqlite3 会话与消息")]
    W -->|VERIFY| V["Verifier 独立验收"]
    W -->|DELIVER 或 RECONCILE| G["DraftGateway 写入或核对"]
```

| 入口 | 你将在这里手写什么 |
| --- | --- |
| [api/main.py](../src/agent_workflow/api/main.py) | 路由注入本机用户和看板服务，任务提交、列表、详情和事件已接通 |
| [api/schemas.py](../src/agent_workflow/api/schemas.py) | Pydantic 对象描述 JSON。`CreateTask` 管输入，`TaskCard`、`TaskDetail` 管信息展示 |
| [api/service.py](../src/agent_workflow/api/service.py) | [LocalTaskBoard](../src/agent_workflow/api/board.py) 实现 `TaskBoard` 协议，人工审批与手动核对路由仍返回 501 |
| [workflow/domain/entities.py](../src/agent_workflow/workflow/domain/entities.py) | 冻结的 dataclass 和枚举，用来传递领域数据。这里没有数据库连接或 HTTP 依赖 |
| [workflow/domain/store.py](../src/agent_workflow/workflow/domain/store.py) | `WorkerStore` 协议与 `Lease`、`RunSnapshot`、`StepResult`。[SQLiteTaskStore](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 提供任务登记与读取，[SQLiteWorkerStore](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 负责领取、续租和提交结果 |
| [workflow/domain/state.py](../src/agent_workflow/workflow/domain/state.py) | 已有第 05 题。`transition` 根据当前状态、事实事件和预算决定单步迁移 |
| [workflow/execution/contracts.py](../src/agent_workflow/workflow/execution/contracts.py) | 定义 `WorkflowRunner`、`AgentExecutor`、`Verifier` 与后续交付协议 |
| [worker.py](../src/agent_workflow/workflow/worker.py) | 装配依赖。[PollingWorker](../src/agent_workflow/workflow/scheduling/polling.py) 管外层轮询，[DefaultWorkflowRunner.run_once](../src/agent_workflow/workflow/scheduling/runner.py) 一次处理一步 |
| [workflow/persistence/sqlite_worker.py](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | 领取与完成分别使用短事务，在事务中核对票据并调用状态机 |
| [workflow/execution/executor.py](../src/agent_workflow/workflow/execution/executor.py) | `HarnessExecutor` 调用 SDK，再核对可选候选 |
| [harness/session.py](../../local-harness/src/agent_harness/harness/session.py) | `HarnessSession` 组装引擎参数，核对真实轮次，按配置保存会话 |
| [engine.py](../../local-harness/src/agent_harness/engine.py) | 继续复用 `run` 同步循环。引擎不需要了解卡片、审批或 PR |

`Protocol` 只声明调用方可依赖的方法。你可以先写满足签名的内存测试替身，再写 SQLite 实现。不要实例化协议本身。`dataclass` 负责保存数据，`BaseModel` 在 HTTP 边界校验格式，数据库约束负责最后一层数据关系。

## 3. 从点击提交到第二次 engine.run

```mermaid
sequenceDiagram
    participant UI as 看板
    participant A as FastAPI 与 LocalTaskBoard
    participant DB as SQLite 任务库
    participant W as Worker
    participant E as AgentExecutor 与引擎
    participant V as 独立验收器
    UI->>A: POST /api/tasks，request_id=create-17
    A->>DB: create，写带会话编号的任务、execute-1 和事件
    DB-->>A: 已提交 run_id=17，session_id=s17
    A-->>UI: 202 PENDING
    W->>DB: claim execute-1，首次 CLAIMED
    DB-->>W: Lease
    W->>E: 首次 start_session，提交首轮目标，成功后绑定 sdk-90
    E-->>W: AgentResult，t1 与候选 A
    W->>DB: finish PATCH_READY，登记 verify-1
    W->>DB: claim verify-1
    W->>V: 核对 A
    V-->>W: R1，20 GiB 用例失败
    W->>DB: finish TEST_FAILED，扣一次预算并排入 execute-2
    W->>DB: claim execute-2
    W->>E: 恢复 sdk-90，补充 R1 中的失败断言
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

[自研适配器](../src/agent_workflow/workflow/execution/executor.py) 首次调用 `start_session()`，修复时调用 `resume_session(run.external_session_id)`，再使用 `session.run(prompt)`。返回完整回答后，适配器核对 ID、轮次和结束原因，同一事务确认执行记录与首次会话绑定。Worker 只使用 `AgentResult`。详见[会话绑定设计](workflow-harness.md)。

## 4. 接口与看板字段

| 方法和路径 | 请求 | 实现成功后的结果 |
| --- | --- | --- |
| `POST /api/tasks` | `CreateTask` | `202 TaskReceipt`，受理后由 Worker 领取 |
| `GET /api/tasks/repositories` | 无 | `200`，已登记的完整 Git 地址列表 |
| `GET /api/tasks` | `status`、`q`、`offset=0`、`limit=20` | `200 TaskPage`，含 items 和 next_offset |
| `GET /api/tasks/{run_id}` | 任务编号 | `200 TaskDetail`，步骤、基线与候选 SHA、当前和历史验收报告、交付、可执行动作 |
| `GET /api/tasks/{run_id}/cost` | 任务编号 | `200 TaskCostView`，任务汇总及分步骤的[模型用量、计量缺口与分币种金额](metering.md)。无权读取和任务不存在均返回 404 |
| `POST /api/tasks/{run_id}/retry` | `RetryTask`，仅含 request_id 和 expected_version | `202 TaskReceipt`，复用原任务、会话和执行步骤 |
| `POST /api/tasks/{run_id}/reverify` | `ReverifyTask`，绑定版本、请求编号、候选和报告 | `202 TaskReceipt`，原任务进入 `VERIFYING`，仅新建验收步骤 |
| `POST /api/tasks/{run_id}/decisions` | `DecideTask` | `501`，人工审批练习接口。自动授权由完成事务写入 |
| `POST /api/tasks/{run_id}/reconcile` | `ReconcileTask` | `501`，人工核对练习接口。Worker 自动核对原操作 |
| `GET /api/tasks/{run_id}/events` | `after_seq=0`、`limit=50` | `200 EventView[]`，序号严格大于游标 |
| `GET /api/tasks/{run_id}/turns/{turn_id}/messages` | 详情中的执行步骤轮次 | `200 MessageView[]`，该轮脱敏消息，按 position 排序 |

`422` 表示格式校验不通过。仓库使用预先登记的完整 Git 地址，实际分支也由服务端校验。

### 用量和金额的两个分母

`GET /api/tasks/{run_id}/cost` 在任务和每一步的 `summary` 中返回 `usage_status` 与 `pricing_status`。用 `collected_attempts / attempt_count` 展示采集完整度，用 `priced_records / record_count` 展示计价完成度。保留 `coverage` 与 `complete_attempts` 的原有综合含义。仅允许本机命令行[补价](metering.md#reprice)，查询接口不会查新价或写库。

### 重新验收原提交

当 `allowed_actions` 包含 `REVERIFY` 时，客户端冻结详情的 `version`、`candidate_sha` 与 `report.report_id`。例如 AG-3 首次重验前，提交到 `POST /api/tasks/3/reverify` 的请求格式如下。示例中的旧版本已失效。

```json
{
  "request_id": "reverify-example-3",
  "expected_version": 9,
  "candidate_sha": "b816eeb6668e4a7647737d90bda33c4a4b84193c",
  "report_id": "eff23092-c4c6-4925-aed8-437368bd0cdc"
}
```

`202` 只确认受理。网络重发时沿用原命令。非提交人和未知任务返回 `404`。版本、候选、报告或资格发生变化，同一请求号换内容时返回 `409`，应重新读取详情。`base_sha` 是首次固定的基线，尚不可读时为 `null`。`report` 表示当前候选已有的最新报告，授权后固定为该授权引用的报告。`previous_reports` 按新到旧返回同一候选最多五份更早的报告。每份报告含毫秒时间 `created_at`、检查项和可选的安全诊断 `diagnosis`。详见[重验时序图和 AG-3 复盘](reverification.md)。

<a id="turn-messages"></a>

### 从执行记录查看本轮消息

打开看板中的「执行记录」，展开某个开发、写测试或修复步骤的「查看本轮消息」。浏览器从任务详情的 `steps[].turn_id` 取值，调用 [GET 消息接口](../src/agent_workflow/api/main.py)。查询过程不会启动 Worker，不会向模型发送请求，也不会修改执行状态。

1. [find_turn](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 在同一条 SQL 中关联工单、执行步骤和已完成的调用。核对提交人、轮次、配置和代次。若旧成功已被新 Worker 采纳，用 `adopted_epoch` 核对步骤，仍按原 `epoch` 查找工作区来源。
2. [消息读取器](../src/agent_workflow/adapters/messages.py) 按这次执行的 `harness_profile` 选取存储。开发和写测试可能各自从第 1 轮开始，必须使用对应记录的 `sdk_session_id`。工单最新的 `external_session_id` 无法代表过往的每个步骤。
3. `local_v1` 通过 [AgentHarness.read_turn](../../local-harness/src/agent_harness/harness/sdk.py) 只读查询自研会话库，保留原始消息位置。`ds_v1` 从 [DeepSeek v4 归档](../src/agent_workflow/adapters/deepseek_archive.py) 按 `external_turn` 定位完整的 `turn/start` 和 `turn/end`，以归档中的顺序作为位置。过滤后的序号可以不连续。
4. 普通对话每条最多预览 2,000 个字符。工具请求的 `text` 展示参数，工具返回的 `text` 展示输出，保留换行和末尾信息，通过 `call_id` 配对。`local_v1` 读取时传入 `include_tool_text=True`，`ds_v1` 读取 `tool/call` 的 `arguments` 和 `tool/result` 的文本内容。服务端遮盖常见凭据，将工具文本中的用户主目录缩写为 `~`。系统提醒、推理块、图片与 SDK 回放元数据不进入响应。

| 返回值 | 含义 |
| --- | --- |
| `200` 和消息数组 | 正常读取，响应禁止缓存 |
| `200 []` | 有执行记录，但找不到可展示的原文或缺少可定位的外部轮次。工作流库中的字符数无法还原对话 |
| `404` | 任务或轮次不存在、不属于当前用户或未被步骤确认 |
| `503` | 会话库不可用、归档损坏、超过大小限制、目录校验失败或缺少读取依赖。可查服务端脱敏堆栈 |

DeepSeek 模式要求 API 能读取 Worker 的 `<data_root>/dsh/` 并可执行 `zstd`。归档和解压后的内容均限制为 16 MiB。隔离代码目录可以回收，需要查阅历史时请保留任务的会话归档。归档会校验工作路径，API 与 Worker 应共享[统一数据目录](../README.md#data-root)。自研模式需要安装 `local` 可选依赖，API 和 Worker 应使用同一份自研会话配置。

在 `agent-workflow/` 执行 `../.venv/bin/python -m unittest tests.api.test_turn_messages -v`，可验证跨任务隔离、采纳旧结果、消息配对、脱敏和缺失归档等行为。

### 可粘贴到 Swagger 的创建请求

```json
{
  "request_id": "create-17",
  "title": "修复磁盘空间告警阈值误判",
  "criteria": "仅在低于 20 GiB 时告警，覆盖 19、20、21 GiB。",
  "kind": "缺陷修复",
  "priority": "高",
  "agent": "Code Agent",
  "repository": "https://github.com/SynapseNetworkAI/agent-demo.git",
  "target_branch": "main"
}
```

预期受理回执如下。后端负责分配任务号与会话号，刷新页面用任务号查询进度。

```json
{"run_id": 17, "session_id": "s17", "status": "PENDING", "version": 1}
```

### 修正配置后，重试原任务

先查看 `GET /api/tasks/17`。假设 `version=3`，且 `allowed_actions` 包含 `RETRY`，向 `POST /api/tasks/17/retry` 提交以下请求。任务详情中的 `step_status` 表示末步状态，`error` 是脱敏说明。

```json
{"request_id": "retry-17-1", "expected_version": 3}
```

成功返回 `202` 和版本 4。工单保持在执行阶段，原步骤变为 `PENDING`，卡片回到「待执行」。自动和手动重试共用相同的 Worker 领取与登记路径。详见[五列分组和重试流程图](../../agent-workflow-web/docs/features.md)。浏览器刷新详情和时间线，Worker 下次才会执行模型预检。模型配置修正后重启使用该配置的进程。无须重新创建任务。

| 情况 | HTTP 结果 |
| --- | --- |
| 同一任务、同一请求号、同一版本重复提交 | 返回首次受理回执。已经领取也不会再排一次 |
| 两次独立点击使用同一个旧版本，或同一请求号换了版本 | 后到者收到 409，刷新详情再决定 |
| 没有安全凭据、次数用尽、任务正在运行或已经成功 | 409，事务不产生写入 |
| 任务不存在或当前提交人不可见 | 404 |
| 请求体多传状态、步骤、配置、尝试编号等字段 | 422 |

详情展示和重试事务共用 [manual_retry_allowed](../src/agent_workflow/workflow/domain/recovery.py)，并由 [FastAPI 回归](../tests/api/test_manual_retry.py) 检验冲突、重复提交、下一次领取和事务回滚。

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

- [TaskApi 与 PythonTaskApi](../../agent-workflow-web/src/data.ts) 通过 Vite 同源代理访问 Python 服务。请求与响应的类型和运行时校验见 [contracts.ts](../../agent-workflow-web/src/contracts.ts)。
- [Task 和 TaskDetail](../../agent-workflow-web/src/domain.ts) 复用任务编号、状态、角色与动作规则。用户提交表单不能指定任务状态、审批人或会话编号。
- [看板](../../agent-workflow-web/src/main.tsx) 每 15 秒重读卡片，[详情弹窗](../../agent-workflow-web/src/Dialogs.tsx) 每 8 秒重读详情，事件序号变化后刷新时间线。展示已确认的步骤，不在前端推演工作流。
- 后端尚未开放审批，`allowed_actions` 为空。真正接入后，前端仍需依据用户看到的版本、完整候选 SHA 和报告编号发送命令。凭证与原始模型响应只留在后端。

## 5. SQLite 数据模型

[工作流 SQL](../sql/schema.sql) 管理 9 张业务表。模型用量通过 `invocation_id` 直接关联执行日志。Worker 采集后，命令行和任务详情读取[同一份费用报告](metering.md)。[Harness SQL](../../local-harness/sql/schema.sql) 管理 3 张会话表。工作流不直接打开 SDK 数据库。自研 SDK 的 `sessions.session_id` 对应 `workflow_runs.external_session_id`，两个库没有跨库外键。工作流凭 `workflow_agent_turns` 确认本步骤的实绩，中途失败先核查 STARTED 记录。

```mermaid
erDiagram
    sessions |o..o| workflow_runs : "通过 external_session_id 关联"
    sessions ||--o{ messages : "按 position 排序"
    sessions ||..o{ context_summaries : "按策略存检查点"
    workflow_runs ||--o{ workflow_steps : "执行与验收"
    workflow_runs ||--o{ workflow_outbox : "事件时间线"
    workflow_steps ||--o{ workflow_agent_turns : "Agent 执行尝试"
    workflow_agent_turns ||--o{ workflow_model_calls : "按尝试和计量粒度绑定"
    workflow_steps ||--o| workflow_candidates : "执行产出"
    workflow_candidates ||--o{ workflow_reports : "指定版本的验收"
    workflow_reports ||--o| workflow_approvals : "通过报告可供审批"
    workflow_approvals ||--o| workflow_operations : "批准后可交付"
```

| 表与实体 | 关键约束与读取方式 |
| --- | --- |
| `workflow_runs` / `WorkflowRun` | `run_id` 为整数主键。`session_id` 是唯一的逻辑标识。`submitted_by + request_id` 防重复提交。当前候选指针开始为空 |
| `workflow_steps` / `WorkflowStep` | 主键为任务号和步骤号。`owner + epoch + lease_until` 表示谁在什么期限内有权提交。只有 EXECUTE 可记录轮次 |
| `workflow_model_calls` | 每次响应或整轮用量一行，同一次尝试只允许一种粒度。通过执行日志的 usage_granularity、expected_usage_count 核对完整度 |
| `workflow_agent_turns` | 每个执行步骤可登记多次尝试，按原代次和尝试序号追踪。[执行日志与恢复](execution-journal.md)说明失败原因、重试和采纳规则 |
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

在 `agent-workflow` 目录执行。建表只在首次或需要补表时离线运行。默认使用 `workflow.data_root` 下的 `workflow.sqlite3`。

```sh
uv sync --locked --all-packages --all-extras
../.venv/bin/python infra/init_db.py
sqlite3 -readonly "$HOME/.agent_workflow/data/workflow.sqlite3" ".tables"
../.venv/bin/python -m unittest tests.api.test_task_api tests.api.test_task_board tests.workflow.test_workflow_schema -v
../.venv/bin/uvicorn agent_workflow.api.main:app --host 127.0.0.1 --port 8000
```

打开 [Swagger 交互文档](http://127.0.0.1:8000/docs) 或 [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)。创建请求格式正确时会持久化任务并返回 `202`，加上 `"status": "READY"` 应得到 `422`。这两个请求都不会调用真实模型。接口测试见 [test_task_api.py](../tests/api/test_task_api.py)，临时数据库样例见 [test_workflow_schema.py](../tests/workflow/test_workflow_schema.py)。

| 练习顺序 | 先做什么 | 如何证明完成 |
| --- | --- | --- |
| 1 | 验证[第 05 题 transition](../src/agent_workflow/workflow/domain/state.py) | 先跑 `tests.workflow.test_workflow_state.WorkflowStateTests.test_claim`，再跑整组 |
| 2 | 阅读已接通的[任务登记与查询测试](../tests/api/test_task_board.py) | 在临时库重复提交同一表单，只出现一张卡、一个会话编号和一个待执行步骤 |
| 3 | 实现 `claim/finish`，注入固定模型、内存工具和 `AgentExecutor` | 一次领取执行一次引擎，详情能按轮次查到工具对。旧租约不能提交 |
| 4 | 接入独立验收，模拟第一次失败、第二次通过 | 同一个 session 出现 t1、t2，修复余额仅减一次。新候选拒绝旧审批 |
| 5 | 接审批和独立的交付测试环境，验证前端授权操作 | 双击批准只登记一次，模拟响应丢失后核对原草稿。没有明确授权不接真实 PR 写入 |

第 2 步已经接通，可以在[本地看板](http://127.0.0.1:5173/)实际提交任务。接下来建议动手完成第 1 步，再做第 3 步。
