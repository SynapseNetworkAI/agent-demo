# 架构设计 · 看板如何接入 agent-workflow

[返回首页](../README.md) · [前端规则](../AGENTS.md) · [后端架构与表关系](../../agent-workflow/docs/fastapi-workflow.md)

## 已接通的路径

```mermaid
sequenceDiagram
    participant U as 新建任务弹窗
    participant C as PythonTaskApi
    participant A as FastAPI 与 LocalTaskBoard
    participant D as SQLiteTaskStore
    participant R as TaskCostReporter
    U->>C: CreateTask 对象，同一命令复用 request_id
    C->>A: POST /api/tasks
    A->>D: create，校验提交人和请求编号
    D->>D: 同一事务保存带会话编号的任务、步骤、事件
    D-->>A: WorkflowRun
    A-->>C: 202 TaskReceipt
    C-->>U: 打开服务端返回编号对应的详情
    U->>C: 刷新列表并读取详情
    C->>A: GET /api/tasks 和 GET /api/tasks/{run_id}
    A->>D: 查询已提交记录
    A-->>C: TaskPage 与 TaskDetail
    C-->>U: 校验后构造 Task 和 TaskDetail
    U->>C: 打开详情时单独查询模型费用
    C->>A: GET /api/tasks/{run_id}/cost
    A->>R: 按服务端身份校验归属并汇总用量
    R-->>A: 任务合计和各个执行步骤小计
    A-->>C: 200 TaskCostView
    C-->>U: 校验任务号和金额格式，按币种展示
    U->>C: 读取任务时间线
    C->>A: GET /api/tasks/{run_id}/events
    A-->>C: 按序号排列的事件
    opt 详情允许 RETRY，提交人修正配置并确认
        U->>C: 冻结 request_id 和 expected_version
        C->>A: POST /api/tasks/{run_id}/retry
        A->>D: 校验权限、证据、预算和版本
        alt 允许重排
            D-->>A: 原步骤 PENDING，记录 MANUAL_RETRY
            A-->>C: 202，返回该次操作的版本
        else 版本变化或不再允许
            A-->>C: 409，重新核对
        end
        C-->>U: 重新读取卡片和详情
    end
```

FastAPI 成功受理后，工单进入 `PENDING`。首步为 `execute-1`，用途是 `DEVELOP`。开发、写测试和修复各自使用独立 SDK 会话。列表和详情通过 `step_purpose` 展示当前职责，PR 链接来自后端确认的交付结果。

## 对象与接口

| 文件 | 核心职责 |
| --- | --- |
| [contracts.ts](../src/contracts.ts) | 与 [Python 请求响应](../../agent-workflow/src/agent_workflow/api/schemas.py) 对齐。定义状态、类别、角色、优先级、动作和证据枚举，复用 Zod 推导类型 |
| [domain.ts](../src/domain.ts) | `Task` 封装卡片行为。`TaskDetail` 继承它并增加复制表单、审批前置条件、命令构造 |
| [data.ts](../src/data.ts) | `TaskApi` 定义服务协议。`PythonTaskApi` 集中负责真实请求、序列化、校验和错误映射 |
| [useResource.ts](../src/useResource.ts) | 查询、取消旧请求、重试和定时重读。写入由用户动作触发 |
| [main.tsx](../src/main.tsx)、[Board.tsx](../src/Board.tsx) | 渲染列表与看板，保留筛选条件和所选任务编号 |
| [Dialogs.tsx](../src/Dialogs.tsx) | 居中弹窗展示实时快照，事件和轮次消息按需加载 |
| [api/main.py](../../agent-workflow/src/agent_workflow/api/main.py) | 依赖注入，限制本地用户，区分请求格式、冲突和数据库异常 |
| [api/board.py](../../agent-workflow/src/agent_workflow/api/board.py) | `LocalTaskBoard` 实现 [TaskBoard 协议](../../agent-workflow/src/agent_workflow/api/service.py)，构造对外可见的数据 |
| [workflow/persistence/sqlite_tasks.py](../../agent-workflow/src/agent_workflow/workflow/persistence/sqlite_tasks.py) | 保证创建事务原子性和请求去重，读取步骤、当前候选与事件 |

```mermaid
classDiagram
    class TaskApi {
        <<interface>>
        repositories()
        list()
        get()
        submit()
        timeline()
        turn()
        send()
    }
    TaskApi <|.. PythonTaskApi
    Task <|-- TaskDetail
    PythonTaskApi ..> Task : 列表
    PythonTaskApi ..> TaskDetail : 单条详情
    Task ..> WorkflowState : 状态映射
    TaskDetail ..> Action : 校验命令
```

## 工单阶段与看板列

任务阶段和执行步骤分别由后端状态机与 Worker 维护。看板、列表和详情统一读取 [Task.state](../src/domain.ts)，详见[五列映射与重试流程图](features.md)。执行、验收和交付阶段的失败共用「失败」列。等待授权的任务在「待验收」列标注「待审批」。前端依据 `allowed_actions` 和当前步骤显示操作，后端在写入前重新校验。

## API 进度

| 接口 | 当前行为 |
| --- | --- |
| `GET /api/tasks/repositories` | 返回已登记 Git 地址。表单允许选择或输入，服务端再次校验 |
| `POST /api/tasks` | 创建成功返回 202，重发相同命令复用原记录，同 ID 不同内容返回 409 |
| `GET /api/tasks` | 查询卡片，支持 status、q、offset 和 limit。前端按 next_offset 读取全部页 |
| `GET /api/tasks/{run_id}` | 返回会话、步骤、验收条件、当前证据和允许的操作 |
| `GET /api/tasks/{run_id}/cost` | [任务与步骤费用](../../agent-workflow/docs/metering.md)。字段由 [Zod 契约](../src/contracts.ts) 校验，`cost_amount` 为纳单位整数字符串 |
| `GET /api/tasks/{run_id}/events` | 按 after_seq 升序查询，limit 每页最多 100 |
| `POST /api/tasks/{run_id}/retry` | 已接通。原命令重发复用请求编号，后端核实后仅重新排队 |
| `POST /api/tasks/{run_id}/reverify` | `ReverifyTask` 绑定请求号、任务版本、候选 SHA 和报告号。确认后新建独立验收步骤，通过后自动交付 |
| `POST /api/tasks/{run_id}/decisions` | 待手写，目前返回 501 |
| `POST /api/tasks/{run_id}/reconcile` | 待手写，目前返回 501 |
| `GET /api/tasks/{run_id}/turns/{turn_id}/messages` | 按步骤的轮次号查询脱敏消息。无可展示原文时显示空状态，读取失败时可重新查询 |

状态名只在 [contracts.ts](../src/contracts.ts) 声明，卡片与详情复用 [domain.ts](../src/domain.ts) 中一份映射。列表每 15 秒重读，详情每 8 秒重读，事件序号变化后重新读取时间线。弹窗关闭时取消未完成的读取。表单失败后原样保留，修改输入后才换请求编号。

费用可能在任务版本不变时补齐。[TaskCosts](../src/Dialogs.tsx) 在详情内每 8 秒独立查询一次，失败时单独提供重试。[CostBreakdown](../src/CostBreakdown.tsx) 复用任务和步骤的汇总类型，只显示服务端已确认的用量与价格，列表无需逐卡请求。

[TaskDetail](../src/domain.ts) 校验后端允许的动作及证据是否匹配。重验和审批都携带候选和报告，`commandAction` 先区分审批的 `decision` 字段，再选择重验接口，避免误发至执行重试。详情按原值展示 `base_sha` 与 `candidate_sha`，保留失败诊断和[同一候选的历史报告](../../agent-workflow/docs/reverification.md)。

费用进度以服务端的 [CostSummaryView](../../agent-workflow/src/agent_workflow/api/schemas.py) 为准。用量采集计算已收齐的执行尝试比例，计价计算已定价的用量记录比例。无分母时显示破折号。[Zod 契约](../src/contracts.ts) 校验两组数量，防止未计价行与已计价行的合计超出实际记录数。前端不根据任务成功或失败估算金额。

```mermaid
flowchart LR
    R["任务和步骤的费用快照"] --> A["已收齐尝试 / 全部尝试"]
    R --> B["已计价行 / 实际记录"]
    A --> C["用量采集完整度"]
    B --> D["计价完成度"]
    C --> E["同一弹窗展示小计和缺口"]
    D --> E
    F["后台补价"] --> G["下次轮询读取新快照"]
    G --> R
```

## 下一步手写

工作区、验收与草稿 PR 核对由 Worker 自动推进。`/decisions` 和手动 `/reconcile` 不阻塞流程。后续可增加脱敏的验收报告查看功能，详见[工作流实现](../../agent-workflow/docs/automated-development.md)。
