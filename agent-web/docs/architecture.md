# 架构设计 · 看板如何接入 agent-workflow

[返回首页](../README.md) · [前端规则](../AGENTS.md) · [后端架构与表关系](../../agent-workflow/docs/fastapi-workflow.md)

## 已接通的路径

```mermaid
sequenceDiagram
    participant U as 新建任务弹窗
    participant C as PythonTaskApi
    participant A as FastAPI 与 LocalTaskBoard
    participant D as SQLiteTaskStore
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
    U->>C: 读取任务时间线
    C->>A: GET /api/tasks/{run_id}/events
    A-->>C: 按序号排列的事件
```

FastAPI 成功受理后，任务在 SQLite 中处于 `PENDING`，第一个 `execute-1` 步骤等待 Worker 领取。一次提交独占一个主 Session。创建时没有模型轮次，等未来真正调用 `engine.run` 后再记录 `turn_id`。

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
| [workflow/sqlite_tasks.py](../../agent-workflow/src/agent_workflow/workflow/sqlite_tasks.py) | 保证创建事务原子性和请求去重，读取步骤、当前候选与事件 |

```mermaid
classDiagram
    class TaskApi {
        <<interface>>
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

## API 进度

| 接口 | 当前行为 |
| --- | --- |
| `POST /api/tasks` | 创建成功返回 202，重发相同命令复用原记录，同 ID 不同内容返回 409 |
| `GET /api/tasks` | 查询卡片，支持 status、q、offset 和 limit。前端按 next_offset 读取全部页 |
| `GET /api/tasks/{run_id}` | 返回会话、步骤、验收条件、当前证据和允许的操作 |
| `GET /api/tasks/{run_id}/events` | 按 after_seq 升序查询，limit 每页最多 100 |
| `POST /api/tasks/{run_id}/decisions` | 待手写，目前返回 501 |
| `POST /api/tasks/{run_id}/reconcile` | 待手写，目前返回 501 |
| `GET /api/tasks/{run_id}/turns/{turn_id}/messages` | 待手写消息授权与脱敏，目前返回 501 |

状态名只在 [contracts.ts](../src/contracts.ts) 声明，卡片与详情复用 [domain.ts](../src/domain.ts) 中一份映射。列表每 15 秒重读，详情每 8 秒重读，事件序号变化后重新读取时间线。弹窗关闭时取消未完成的读取。表单失败后原样保留，修改输入后才换请求编号。

## 下一步手写

从 [transition](../../agent-workflow/src/agent_workflow/workflow/state.py) 开始。实现 Worker 领取、步骤完成和 [AgentExecutor](../../agent-workflow/src/agent_workflow/workflow/runner.py)。任务写入和查询都可继续用现有链路。等授权、验收与远端核对准备好，再由服务端开放 `allowed_actions`。
