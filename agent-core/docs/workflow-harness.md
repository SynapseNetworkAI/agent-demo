# 一个工作流，三种 Agent 执行方式

[项目首页](../readme.md) · [Worker 分派与执行](workflow-process.md#execute) · [当前引擎循环](agent-loop.md) · [并发领取](workflow-claim.md)

**建议先在现有 `agent-core` 中分清职责，再在同一 Git 仓库中拆成两个 Python 子项目。** 前端 `agent-web` 保持不变。保留本地 Python 调用，一个 Worker 进程就能选择执行器。第一阶段无需新增 HTTP 服务、消息队列或独立 Git 仓库。

**当前进度**　[worker.py](../src/agent_core/workflow/worker.py) 已装配 `AgentHarness → EngineAgentExecutor`。[自研 SDK](../src/agent_core/harness/sdk.py) 与[执行器](../src/agent_core/workflow/executor.py) 留有三个手写方法，按[练习 E 和时序图](workflow-process.md#harness)逐个完成。下文的独立子项目、第三方 SDK 路由和新增数据库字段仍是后续方案。

## 1. 先确定你要替换的是哪一层

| 需求 | 配置入口 | 谁负责循环和上下文 |
| --- | --- | --- |
| 继续手写循环，调用 DeepSeek 模型 API | 本地 Harness，`model.provider = "deepseek"` | 自己的 `engine.run`、`ContextManager` 和工具注册表 |
| 同一套循环换用 OpenAI 模型 API | 本地 Harness，`model.provider = "openai"` | 仍由本地引擎负责。项目里的 OpenAI 适配器尚待完成 |
| 把本次执行委托给 DeepSeek Harness | 选择 DeepSeek Harness SDK 适配器 | DeepSeek Harness 运行时 |
| 把本次执行委托给 Codex | 选择 Codex SDK 适配器 | Codex 运行时 |

[Model.decide](../src/agent_core/contracts.py) 只做一次模型决策，交回 `Call` 或 `Answer`。[AgentExecutor.execute](../src/agent_core/workflow/runner.py) 负责一次完整的执行步骤。第三方 Agent SDK 应接在后者。把它包进 `model.decide` 会让两个循环同时管理工具和历史，难以判断是哪一层发起了操作。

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
├── agent-web/                         现有看板，只调用 Workflow API
├── agent-workflow/                    业务应用，包名 agent_workflow
│   ├── pyproject.toml
│   ├── config/application.toml         部署的统一配置入口
│   ├── sql/                           任务、步骤、候选、验收、审批、交付、事件
│   └── src/agent_workflow/
│       ├── api/                       保持 /api/tasks 接口
│       ├── workflow/                  Worker、状态机、租约、AgentExecutor、AgentResult
│       ├── adapters/                   local.py、deepseek.py、codex.py
│       ├── bootstrap.py                从已验证配置装配执行器
│       └── workspace/                 分配工作区、检查差异、登记候选提交
└── agent-harness/                     可独立使用的 Python 库，包名 agent_harness
    ├── pyproject.toml
    ├── sql/                           会话、原文消息、增量摘要
    └── src/agent_harness/
        ├── sdk.py                     本地库的公开入口
        ├── engine.py                  自己手写的 Agent Loop
        ├── contracts.py               Message、Call、Answer、Model、Tool
        ├── models/                    直接访问模型 API 的适配器
        ├── context/                   Token 计量、窗口、摘要
        ├── session/                   本地会话管理
        └── tools/                     本地工具及注册表
```

**依赖只朝一个方向。** Workflow 的本地适配器导入 `agent_harness` 的公开 SDK。Harness 可以在无 FastAPI、无任务表、无 Worker 的环境里运行。仅使用 Codex 的 Worker 也应能在未安装本地分词器的环境里启动。任务实体、`Candidate`、`StepResult` 和 PR 操作都留在 Workflow。

两边都有“工具”，可以按权限来划分。Harness 可以获得任务工作区内的读写或测试能力。仓库选择、写入范围、可信候选核验、审批决定和 PR 凭据由工作流掌管。用户传入的仓库别名先经白名单解析，避免直接用作路径或命令。

## 3. 从已有的 AgentExecutor 开始

现有 [runner.py](../src/agent_core/workflow/runner.py) 已经有需要的接口，`DefaultWorkflowRunner._execute` 继续使用 `self.executor.execute`。先保留同一份入参和返回值，不再加一个签名相同的接口。

| 层次 | 输入 | 正常返回 | 归属 |
| --- | --- | --- | --- |
| `AgentExecutor.execute` | `WorkflowRun`、`WorkflowStep`、关键字 `prompt` | `AgentResult`，含真实轮次、回答、可选候选 | Workflow 的稳定接口 |
| 自研 `Harness.run` | `prompt`、`session_id` 和可选的 `workspace` | `HarnessResult`，含 `session_id`、`turn_id`、`answer` | 自研库公开 API |
| 供应商 SDK | 供应商定义的会话或线程、输入和执行选项 | 供应商结果对象 | 只在对应适配器内访问 |
| `_execute` | 领取后的快照及执行器结果 | `StepResult`，供 `finish` 核验提交 | Workflow |

当前在 `agent-core` 中使用同步接口。对外只需从 [agent_core.harness](../src/agent_core/harness/__init__.py) 导入公开类型。下例是 Worker 的装配关系，`settings` 沿用入口已加载的配置。

```python
from agent_core.harness import AgentHarness, Harness
from agent_core.workflow.executor import EngineAgentExecutor

harness: Harness = AgentHarness(settings=settings)
executor = EngineAgentExecutor(harness=harness)
```

[SDK](../src/agent_core/harness/sdk.py) 负责选择模型、打开会话和上下文、调用 `engine.run`、识别真实 `turn_id` 和按配置保存。`workspace` 预留给已授权的工作区工具。当前没有分配工作目录，默认值为 `None`。[执行器](../src/agent_core/workflow/executor.py) 负责核对结果、查找候选并组装 `AgentResult`。新增第三方适配器时，复用同一个工作区检查和结果组装函数，避免各写一套 Git 判断。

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

建议由 `agent-workflow` 读取统一的 `config/application.toml`，只把选中的配置对象传给适配器。下面展示新增键和原有模型选择键的关系，省略了其他必填项。当前 [配置加载器](../src/agent_core/config/loader.py) 尚不支持这套选择逻辑。

```toml
[harness]
default_profile = "local_v1"  # 新任务默认值，也可以选择 ds_v1 或 codex_v1

[harness.profiles.local_v1]
backend = "local"

[model]
provider = "deepseek"         # 仅本地引擎读这里，沿用已有模型配置

[harness.profiles.ds_v1]
backend = "deepseek_harness"
home_root = "./data/dsh"      # 工作流自定义的根目录，适配器据此解析隔离的 dsh_home

[harness.profiles.codex_v1]
backend = "codex"
sandbox = "workspace-write"   # 应用选项，由适配器映射到 SDK 的 Sandbox 枚举
```

建议的工厂映射如下。三个适配器类名中，只有 `EngineAgentExecutor` 在现有项目中已有定义。

| 配置中的 backend | 工厂创建的 AgentExecutor | 需要加载的库 |
| --- | --- | --- |
| `local` | `EngineAgentExecutor` | 自研 `agent-harness` |
| `deepseek_harness` | `DeepSeekHarnessExecutor` | `deepseek-harness-sdk` |
| `codex` | `CodexExecutor` | `openai-codex` |

1. **启动时**把 `backend` 解析为枚举，注册受信任的适配器构造函数。仅在选中相应实现时导入可选 SDK，缺依赖则报告配置错误。不要从前端接收任意 Python 导入路径。密钥和登录状态由运行环境管理。
2. **创建任务时**把配置名写入任务，例如 `codex_v1`。为已有任务保留旧配置，模型或权限发生不兼容变更时新增配置名。重发同一个创建请求沿用原绑定。
3. **执行时**让 Worker 按已绑定的配置选择执行器。第一版同一进程只服务一种配置时，可由启动工厂直接注入实例，领取查询和事务内复核均只放行它支持的任务。多配置共存时，可以注入同样实现 `AgentExecutor` 的路由器，按 `run.harness_profile` 从注册表选择具体执行器。保留 `_execute` 的调用方式，避免在状态机里判断 SDK 类型。
4. **更改默认值时**仅影响新任务。已有任务继续用原配置，无法恢复时暂停。确需跨 SDK 迁移时要显式新建会话并移交任务说明、最新提交和失败报告，保留旧绑定用于追溯。

依赖管理可以使用 [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/)。两个子项目各有 `pyproject.toml`，共享锁文件。Workflow 的本地适配器将自研库声明为可选的工作区依赖，DeepSeek 和 Codex 分别作为可选依赖组。CI 分别验证每种最小安装，避免开发机的全量依赖掩盖隐式导入。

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

### 需要持久化什么

- **工单绑定**。保留 `run_id` 和 `session_id`。第一版一张卡固定一个执行配置，建议给 `workflow_runs` 增加 `harness_profile`、可空的 `external_session_id` 和受控的 `workspace_key`。本地引擎用现有 `session_id`。外部 ID 只在相应运行时和持久环境中有意义，多机调度要让 Worker 能恢复同一工作区、凭据上下文和会话状态。
- **轮次记录**。自研 SDK 沿用已保存消息中的真实 `turn_id`。外部 SDK 无法保证返回同构的轮次号，建议在 Workflow 侧保存一条可追溯的执行记录，按 `(run_id, step_id)` 唯一，保存本地轮次编号、外部轮次引用（若有）和脱敏输入输出。先持久化再交回 `AgentResult.turn_id`。外部记录单独查询，不伪造本地工具消息，不把外部线程号复用为每一轮的 ID。
- **执行权与恢复**。图中提前记录绑定适用于外部 SDK。首次发出任务输入前，能拿到会话 ID 就通过短事务保存。当前 `AgentExecutor.execute` 未接收票据，因此增加绑定写入时，由 Worker 为本次调用注入绑定回调，携带当前 `Lease` 校验 owner、epoch、有效期和任务版本。新增绑定若推进了任务版本，后续续租和提交应沿用更新后的票据。模型运行期间不持有写事务，耗时操作由 Worker 负责续租。
- **证据边界**。首次启动的句柄可能尚未落盘。外部调用中断、恢复失败、租约到期或 `finish` 前宕机时，先核实已有轮次和工作区，缺证据时暂停。轮次记录和租约不能保证外部写操作只发生一次。避免给两个执行器同时写同一工作区的权限。
- **候选与交付**。各 SDK 都可能只修改文件而未生成 Git 提交。先核对本步开始时的基线和实际差异。若策略允许，由受控工作区组件生成候选提交，否则缺少有效提交就记录受阻。模型回答中提到的 SHA、自己的测试结论、已保存的会话都不能替代独立验收和人工批准。

### 现有数据库先怎样处理

当前 [schema.sql](../sql/schema.sql) 有 3 张会话表和 7 张工作流表。`workflow_runs.session_id` 外键指向 `sessions`，[SQLiteTaskStore.create](../src/agent_core/workflow/sqlite_tasks.py) 在同一事务先创建空会话再登记任务。**拆 Python 包时先保留一个 SQLite 文件和当前外键**，继续离线建表，将部署用的建表脚本集中管理。目录图里的两组 SQL 表示逻辑归属。

后续若要让 Workflow 完全独立，先把 `session_id` 定义为 Workflow 自己管理的逻辑标识，迁移外键与创建事务，再由自研库管理自己的消息和摘要。查询详情按执行配置选择对应的历史来源。先验证原有会话能恢复，再考虑拆数据库。新增列和记录表需单独的离线迁移，现有 `CREATE TABLE IF NOT EXISTS` 不会为旧表自动补列。

## 7. 按什么顺序改现有项目

| 阶段 | 具体动作 | 验收方法 |
| --- | --- | --- |
| 1. 完成本地链路 | 先修 [Worker 的 _execute](../src/agent_core/workflow/worker.py) 在编号不符时仍携带错误候选的问题。再按 [手写 E](workflow-process.md#harness) 完成 `AgentHarness._turn_id`、`AgentHarness.run` 和 `EngineAgentExecutor.execute` | [ExecuteTests](../tests/workflow/process_lab.py) 拒绝错配候选，[执行器练习](../tests/workflow/executor_lab.py) 验证会话保存和异常路径 |
| 2. 固定 SDK 边界 | 复用现有 `Harness.run` 接口，让 [Worker 入口](../src/agent_core/workflow/worker.py) 通过工厂选择执行器。工具与模型装配留在自研 SDK 一侧 | 自研 SDK 在没有看板的情况下可以独立运行。切换执行器时 `_process` 与状态机不用修改 |
| 3. 引入第二个执行器 | 增加任务配置绑定、执行记录、工作区核验和可选 SDK 依赖。先在隔离工作区试一次只读调用与会话恢复 | 改默认配置后旧工单恢复原会话，新工单使用新配置。未产生候选的代码任务不会被误判为可验收 |
| 4. 落实工作流保障 | 完成 `finish`、续租和失租处理，再验证实际写入、独立验收及失败恢复。明确工具授权与人工 PR 审批的边界 | 过期执行者无法覆盖新结果，未经批准不会发起 PR。再接入第三个适配器并复用同一组测试 |
| 5. 物理拆包 | 提取 [任务仓储](../src/agent_core/workflow/sqlite_tasks.py) 对 [会话数据库检查](../src/agent_core/session/sqllite/database.py) 的依赖，调整 [FastAPI](../src/agent_core/api/main.py) 的数据库配置。最后移动目录，拆分依赖和测试 | 单独安装任一子项目均可导入。仅使用外部 SDK 时无需读取本地模型密钥、初始化分词器或访问自研引擎的内部类 |

如果业务要求多个执行器并发写入同一工单，或需要不同机器之间的排队、隔离和独立扩容，再评估单独的远程执行服务。当前的学习项目先把一个完整的执行步骤做成可替换的接口，就能验证这套设计。
