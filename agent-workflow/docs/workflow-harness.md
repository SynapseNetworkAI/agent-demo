# 一个工作流，三种 Agent 执行方式

[项目首页](../../agent-harness/README.md) · [Worker 分派与执行](workflow-process.md#execute) · [当前引擎循环](../../agent-harness/docs/agent-loop.md) · [并发领取](workflow-claim.md)

**已经拆成两个 Python 子项目。** [agent-harness](../../agent-harness/README.md) 提供自研接口，[agent-workflow](../README.md) 负责看板和调度。先读[拆分后的调试与手写路线](next-steps.md)。下图展示完整目标，其中 Codex、可写工作区、验收和交付仍是后续规划。

## 1. 先确定你要替换的是哪一层

| 需求 | 配置入口 | 谁负责循环和上下文 |
| --- | --- | --- |
| 继续手写循环，调用 DeepSeek 模型 API | 本地 Harness，`model.provider = "deepseek"` | 自己的 `engine.run`、`ContextManager` 和工具注册表 |
| 同一套循环换用 OpenAI 模型 API | 本地 Harness，`model.provider = "openai"` | 仍由本地引擎负责。项目里的 OpenAI 适配器尚待完成 |
| 把本次执行委托给 DeepSeek Harness | 选择 DeepSeek Harness SDK 适配器 | DeepSeek Harness 运行时 |
| 把本次执行委托给 Codex | 选择 Codex SDK 适配器 | Codex 运行时 |

[Model.decide](../../agent-harness/src/agent_harness/contracts.py) 只做一次模型决策，交回 `Call` 或 `Answer`。[AgentExecutor.execute](../src/agent_workflow/workflow/runner.py) 负责一次完整的执行步骤。第三方 Agent SDK 应接在后者。把它包进 `model.decide` 会让两个循环同时管理工具和历史，难以判断是哪一层发起了操作。

```mermaid
flowchart TD
    UI["agent-web 提交任务"] --> API["agent-workflow · FastAPI"]
    API --> DB["任务入队，保存执行配置"]
    DB --> W["Worker 领取一个 EXECUTE"]
    W --> R["按工单配置选择 AgentExecutor"]
    R -->|local| L["本地适配器"]
    R -->|deepseek_harness| D["DeepSeek 适配器"]
    R -->|codex| C["Codex 适配器"]
    L --> H["agent-harness SDK"]
    H --> M["engine.run 与 Model.decide"]
    D --> DS["DeepSeek Harness 运行时"]
    C --> CS["Codex 运行时"]
    M --> E["核对执行结果与工作区证据"]
    DS --> E
    CS --> E
    E --> F["Worker 提交 StepResult"]
    F -->|有有效候选| V["另领 VERIFY · 独立验收"]
    F -->|无有效候选| B["记录受阻原因"]
    V -->|通过| A["人工审批"]
    A -->|批准| P["交付器创建并核对草稿 PR"]
```

图中三个分支每次只走一个。验收失败且还有修复机会时，工作流创建新的 `EXECUTE` 步骤。续租、审批、交付和过期恢复不因更换 SDK 而改变。

## 2. 两个子项目如何划分

```text
agent-demo/
├── pyproject.toml、uv.lock            uv workspace 和共享锁文件
├── agent-web/                         前端只访问 /api/tasks
├── agent-workflow/
│   ├── config/、sql/、data/、infra/    任务库、外部 SDK 目录与启动脚本
│   ├── pyproject.toml                 选装 local 或 deepseek
│   ├── tests/                         HTTP、事务、适配器与官方运行时联调
│   └── src/agent_workflow/
│       ├── api/                       FastAPI 与任务看板
│       ├── workflow/                  Worker、租约、候选与执行记录
│       ├── adapters/deepseek.py       官方 SDK 和持久会话
│       ├── workflow/executor.py       自研 SDK 的适配器练习
│       ├── bootstrap.py               仅导入选中的 SDK
│       └── config.py、database.py      工作流配置解析与 SQLite 连接管理
└── agent-harness/
    ├── config/、sql/、data/、infra/    自研模型、分词器、会话库与命令行
    ├── pyproject.toml
    ├── tests/                         SDK、引擎、会话、上下文和模型适配器
    └── src/agent_harness/
        ├── harness/sdk.py             自研 SDK 接口与手写入口
        ├── engine.py、contracts.py     Agent Loop 和模型协议
        └── models/、context/、session/、tools/
```

**依赖只朝一个方向。** Workflow 的本地适配器导入 `agent_harness` 的公开 SDK。Harness 可以在无 FastAPI、无任务表、无 Worker 的环境里运行。仅使用 Codex 的 Worker 也应能在未安装本地分词器的环境里启动。任务实体、`Candidate`、`StepResult` 和 PR 操作都留在 Workflow。

两边都有“工具”，可以按权限来划分。Harness 可以获得任务工作区内的读写或测试能力。仓库选择、写入范围、可信候选核验、审批决定和 PR 凭据由工作流掌管。用户传入的仓库别名先经白名单解析，避免直接用作路径或命令。

## 3. 从已有的 AgentExecutor 开始

现有 [runner.py](../src/agent_workflow/workflow/runner.py) 已经有需要的接口，`DefaultWorkflowRunner._execute` 继续使用 `self.executor.execute`。先保留同一份入参和返回值，不再加一个签名相同的接口。

| 层次 | 输入 | 正常返回 | 归属 |
| --- | --- | --- | --- |
| `AgentExecutor.execute` | `WorkflowRun`、`WorkflowStep`、关键字 `prompt` | `AgentResult`，含真实轮次、回答、可选候选 | Workflow 的稳定接口 |
| 自研 `Harness.run` | `prompt`、`session_id` 和可选的 `workspace` | `HarnessResult`，含 `session_id`、`turn_id`、`answer` | 自研库公开 API |
| 供应商 SDK | 供应商定义的会话或线程、输入和执行选项 | 供应商结果对象 | 只在对应适配器内访问 |
| `_execute` | 领取后的快照及执行器结果 | `StepResult`，供 `finish` 核验提交 | Workflow |

本地执行器使用同步接口。下例只展示本地分支。`settings` 由 [工厂](../src/agent_workflow/bootstrap.py) 通过自研 SDK 的配置入口获取，工作流的数据库选项只影响任务库。

```python
from agent_harness import AgentHarness, Harness
from agent_harness.config import load_settings
from agent_workflow.workflow.executor import EngineAgentExecutor

settings = load_settings()
harness: Harness = AgentHarness(settings=settings)
executor = EngineAgentExecutor(harness=harness)
```

[SDK](../../agent-harness/src/agent_harness/harness/sdk.py) 负责选择模型、打开会话和上下文、调用 `engine.run`、识别真实 `turn_id` 和按配置保存。`workspace` 预留给已授权的工作区工具。自研分支当前没有分配工作目录，默认值为 `None`。[执行器](../src/agent_workflow/workflow/executor.py) 负责核对结果、查找候选并组装 `AgentResult`。新增第三方适配器时，复用同一个工作区检查和结果组装函数，避免各写一套 Git 判断。

- **本地适配器**沿用 `EngineAgentExecutor`。本地 SDK 完成会话保存后，原样传回本轮 `turn_id`。原始消息只写一次。
- **DeepSeek 适配器**使用 `DeepSeekHarness` 高层入口。首次建立会话并执行，后续恢复已绑定的会话。按 SDK 返回的终止结果和事件区分完成、中断、异常。
- **Codex 适配器**负责线程创建、恢复、执行和结果转换。不要把 Codex 的 Thread 当作自研模型的一条 Message。
- **公共处理**只在执行正常结束后接受结果。确认候选的 `run_id` 和 `step_id` 同时匹配，再交给验收。仅有回答、无有效候选时保留本轮记录，返回 `EXECUTION_BLOCKED` 并清空候选。超时且执行结果未知，先核对工作区和已有执行记录，不自动改用另一家 SDK 重跑。

## 4. 对照两个官方 Python SDK

### DeepSeek Harness

你提供的 [client.py](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/src/deepseek_harness/client.py) 是底层 `HarnessClient`，处理子进程、JSON-RPC、通知和请求。一般任务接入优先看 [api.py 的 DeepSeekHarness 和 Session](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/src/deepseek_harness/api.py) 及 [Python SDK 使用说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md)。

| 场景 | 适配器需要知道的接口 |
| --- | --- |
| 安装和启动 | [deepseek-harness-sdk](https://pypi.org/project/deepseek-harness-sdk/) 提供 `deepseek_harness`。显式指定 `dsh_home` 或 `DSH_HOME`，`cwd` 指向该任务工作区 |
| 首次执行 | `harness.start_session(...)` 后对 Session 调用 `run(...)`，或使用 `harness.run(...)`。保存实际会话 ID |
| 重启后修复 | 复用同一份持久目录和工作区，使用 `harness.resume_session(saved_id)` 恢复，再对返回的 Session 调用 `run(...)` |
| 读取结果 | `RunResult` 提供 `session_id`、`final_response` 和 `finish_reason` 等信息。文本可能为空，检查实际终止结果 |

同名 `start_session` 句柄不能替代显式恢复。恢复失败时应把原因交给工作流，避免自动另开会话。SDK 支持原生命令，向它传入经过应用组装的任务描述，避免将不可信的首段输入直接解释成命令。详见 [SDK 的会话恢复和命令说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md#run-text-and-commands)。

### Codex SDK

[Codex SDK 的 Python 文档](https://learn.chatgpt.com/zh-Hans/docs/codex-sdk#python-%E5%BA%93) 描述了对本地 Codex app-server 的控制。Python 包是 [openai-codex](https://pypi.org/project/openai-codex/)，导入名 `openai_codex`。当前 Worker 是同步的，可以从 `Codex` 开始。

| 场景 | 适配器需要知道的接口 |
| --- | --- |
| 首次执行 | 在授权工作区中 `codex.thread_start(...)`，保存 `thread.id`，再调用 `thread.run(prompt)` |
| 本进程继续 | 复用同一个 Thread 再调用 `run` |
| 重启后修复 | 在能读取同一份 Codex 本地状态的环境中调用 `codex.thread_resume(thread_id)` |
| 读取结果 | 读取 `result.final_response`，另行核对本步骤实际产生的代码变更 |

按任务选择合适的沙箱，先用只读任务验证集成，再给代码修改任务授权隔离的工作区。参考 [线程恢复](https://learn.chatgpt.com/docs/codex-sdk#continue-and-resume-a-thread) 和 [沙箱选项](https://learn.chatgpt.com/docs/codex-sdk#sandbox-presets)。SDK 请求的工具执行授权和看板里的 PR 审批分属两个环节，不能互相替代。

## 5. 一个配置入口，两个选择维度

[工作流配置](../config/application.toml) 的 `harness.default_profile` 选择新任务的执行器。默认 `ds_v1`。[Harness 配置](../../agent-harness/config/application.toml) 的 `model.provider` 只选择自研 SDK 使用的模型。两者都可以使用 DeepSeek，但执行工具和管理历史的代码完全不同。

| 配置名 | Worker 事先装配的对象 | 依赖 |
| --- | --- | --- |
| `ds_v1` | [DeepSeekHarnessExecutor](../src/agent_workflow/adapters/deepseek.py) | 官方 `deepseek-harness-sdk==0.3.0rc2` 及其同版本运行时 |
| `local_v1` | [EngineAgentExecutor](../src/agent_workflow/workflow/executor.py) | 工作区 `agent-harness`，三个方法待写 |
| Codex | 设计预留 | 当前未注册，未知后端启动时报错 |

[配置加载器](../src/agent_workflow/config.py) 读取部署设置。[工厂](../src/agent_workflow/bootstrap.py) 在领取前实例化一种适配器。不同执行配置可分别启动一个 Worker。创建事务将配置名保存到工单，重发请求复用原绑定。`next_step` 与 `claim` 使用相同的配置过滤条件。一个实例只会领自己支持的工单。更改默认值不会迁移旧会话。不兼容的配置请使用新名字，旧任务完成前保留其目录和旧配置。

官方 SDK 通过 `start_session` 取得新句柄。调用方先记录外部编号，再使用固定的 `/permission read-only` 切换权限。恢复时显式传入只读策略。应用先组装任务提示词，拒绝将用户输入直接作为原生命令。结果必须匹配会话、终止原因为 `completed` 且有正文。具体检查见[只读接入测试](../tests/workflow/test_harness.py)和[真实进程联调](../tests/workflow/runtime_lab.py)。

## 6. 用工单 17 推演一次修复

假设当前默认值是 `codex_v1`，首次运行后改为 `ds_v1`。下面的编号仅用于示意。

| 对象 | 工单 17 首次执行 | 工单 17 修复 | 新工单 18 |
| --- | --- | --- | --- |
| 工单与本地逻辑会话 | `17 / s17` | `17 / s17` | `18 / s18` |
| 执行配置 | `codex_v1` | `codex_v1` | `ds_v1` |
| 外部会话 | 创建并记录 Thread C17 | 恢复 Thread C17 | 创建 Session D18 |
| 步骤及领取代次 | `execute-1 / 1` | `execute-2 / 1` | `execute-1 / 1` |
| 工作流可查的轮次 | `t1` | `t2` | `t3` |
| 工作区证据 | 提交 A | 在 A 基础上修复，得到 B | 独立工作区 |

```mermaid
sequenceDiagram
    participant W as Worker
    participant DB as 工作流仓储
    participant A as SDK 适配器
    participant S as Agent 运行时
    participant G as 受控工作区
    W->>DB: 领取 execute-1，读取工单绑定
    W->>A: 工单 17、步骤和提问
    A->>S: 创建会话，取得 C17
    A->>DB: 核对租约，保存首次会话绑定
    A->>S: 提交本轮输入
    S->>G: 在授权范围内读写
    S-->>A: 本轮结果
    A->>G: 核对实际差异和候选 A
    A-->>W: 交回 t1、回答和候选
    W->>DB: finish 复核票据并提交结果
    Note over W,DB: 另一次调度完成独立验收，A 未通过且允许修复
    W->>DB: 领取 execute-2，取得同一配置及 C17
    W->>A: 原任务和本次失败项
    A->>S: 恢复 C17，再执行一轮
    S-->>A: 返回修复结果
    A->>G: 核对新候选 B
    A-->>W: 交回 t2、回答和候选 B
    W->>DB: finish 后再独立验收 B
```

### 当前已经持久化什么

- [建表脚本](../sql/schema.sql) 管理工作流八张表。[自研会话库](../../agent-harness/sql/schema.sql) 独立维护消息和摘要。`workflow_runs` 记录 `harness_profile` 和 `external_session_id`。服务端创建的本地 `session_id` 同时作为目录键，先解析为 UUID，再定位任务目录。浏览器不能直接提供目录。
- [ExecutionJournal](../src/agent_workflow/workflow/turn_store.py) 复用领取后的任务和步骤快照，在同一写事务内重验配置、任务版本、持有人、代次与期限。`begin` 先绑定并写入 `STARTED`，`complete` 再核对并写入 `COMPLETED`。两者都不推进工作流版本。`(run_id, step_id)` 唯一，遇到不明结果先暂停核对。
- 记录表仅存本地轮次、外部轮次、状态、文本长度和时间。真实历史留在对应 SDK。`finish` 单独验证租约并提交工作流结果。自动恢复、心跳、有效候选入库和独立验收见[下一阶段计划](next-steps.md)。
- [离线初始化脚本](../infra/init_db.py) 按 `workflow.database` 选择数据库，执行[工作流建表脚本](../sql/schema.sql)。API 和 Worker 不在运行中建表。
