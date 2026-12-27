# 一个工作流，三种 Agent 执行方式

> 完整自动流程见[从开发到草稿 PR](automated-development.md)。下文的单步与只读示例用于调试。当前 `ds_v1` 使用隔离副本，跨开发、写测试和修复步骤传递提交，不共享 SDK 对话。

[项目首页](../../README.md) · [Worker 分派与执行](workflow-process.md#execute) · [当前引擎循环](../../agent-harness/docs/agent-loop.md) · [并发领取](workflow-claim.md)

**已经拆成两个 Python 子项目。** [agent-harness](../../agent-harness/README.md) 提供自研接口，[agent-workflow](../README.md) 负责看板和调度。先读[拆分后的调试与手写路线](next-steps.md)。下图展示完整目标，其中 Codex、自动准备代码副本、独立验收和交付仍是后续规划。

## 1. 先确定你要替换的是哪一层

| 需求 | 配置入口 | 谁负责循环和上下文 |
| --- | --- | --- |
| 继续手写循环，调用 DeepSeek 模型 API | 本地 Harness，`model.provider = "deepseek"` | 自己的 `engine.run`、`ContextManager` 和工具注册表 |
| 同一套循环换用 OpenAI 模型 API | 本地 Harness，`model.provider = "openai"` | 仍由本地引擎负责。项目里的 OpenAI 适配器尚待完成 |
| 把本次执行委托给 DeepSeek Harness | 选择 DeepSeek Harness SDK 适配器 | DeepSeek Harness 运行时 |
| 把本次执行委托给 Codex | 选择 Codex SDK 适配器 | Codex 运行时 |

[Model.decide](../../agent-harness/src/agent_harness/contracts.py) 只做一次模型决策，交回 `Call` 或 `Answer`。[AgentExecutor.execute](../src/agent_workflow/workflow/execution/contracts.py) 负责一次完整的执行步骤。第三方 Agent SDK 应接在后者。把它包进 `model.decide` 会让两个循环同时管理工具和历史，难以判断是哪一层发起了操作。

```mermaid
flowchart TD
    UI["agent-web 提交任务"] --> API["agent-workflow · FastAPI"]
    API --> DB["任务入队，保存执行配置"]
    Boot["Worker 按配置装配执行器并 initialize"] --> Q["next_step 只读查找匹配的步骤"]
    DB --> Q
    Q -->|有候选| Gate{"模型预检通过或允许跳过？"}
    Q -->|空队列| Idle["IDLE"]
    Gate -->|否| Down["抛出 ExecutorUnavailableError"]
    Gate -->|是| W{"claim 是否成功？"}
    W -->|否| Race["CLAIM_CONFLICT"]
    W -->|是| Snap{"检查快照与票据"}
    Snap -->|身份矛盾| Bad["抛出 WorkflowDataError"]
    Snap -->|已失效| Lost["LEASE_LOST"]
    Snap -->|有效| R["首次 EXECUTE 使用已装配的 AgentExecutor"]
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
│       ├── workflow/execution/executor.py       自研 SDK 的适配器
│       ├── bootstrap.py               仅导入选中的 SDK
│       └── config.py、database.py      工作流配置解析与 SQLite 连接管理
└── agent-harness/
    ├── config/、sql/、data/、infra/    自研模型、分词器、会话库与命令行
    ├── pyproject.toml
    ├── tests/                         SDK、引擎、会话、上下文和模型适配器
    └── src/agent_harness/
        ├── harness/sdk.py             start_session 和 resume_session
        ├── harness/session.py         HarnessSession.run 与轮次校验
        ├── harness/result.py          EngineResult 和 RunResult
        ├── engine.py、contracts.py     Agent Loop 和模型协议
        └── models/、context/、session/、tools/
```

**依赖只朝一个方向。** Workflow 的本地适配器导入 `agent_harness` 的公开 SDK。Harness 可以在无 FastAPI、无任务表、无 Worker 的环境里运行。仅使用 Codex 的 Worker 也应能在未安装本地分词器的环境里启动。任务实体、`Candidate`、`StepResult` 和 PR 操作都留在 Workflow。

两边都有“工具”，可以按权限来划分。Harness 可以获得任务工作区内的读写或测试能力。仓库选择、写入范围、可信候选核验、审批决定和 PR 凭据由工作流掌管。用户传入的仓库别名先经白名单解析，避免直接用作路径或命令。

## 3. 两个 ID 的归属与绑定时机

[任务创建](../src/agent_workflow/workflow/persistence/sqlite_tasks.py)只生成 Workflow 的逻辑编号。看板仍然得到 `run_id` 和 `session_id`，不会获得选择 SDK 会话的权限。首次执行时适配器不向 SDK 指定会话号。SDK 返回的编号在它自己的命名空间叫 `session_id`，在任务表中叫 `external_session_id`。

| 数据 | 示例 | 谁产生，谁使用 |
| --- | --- | --- |
| `workflow_runs.run_id` | 17 | 看板查任务、Worker 领步骤 |
| `workflow_runs.session_id` | wf-17 | Workflow 分配的追踪号，DeepSeek 用它定位本机目录 |
| `workflow_runs.harness_profile` | local_v1 | 入队时固定，之后按原配置恢复 |
| `workflow_runs.external_session_id` | sdk-90 | 首次业务执行成功后绑定。自研对应 `sessions.session_id`，DeepSeek 对应 `session.id` |
| `workflow_agent_turns.sdk_session_id` | sdk-90 | 请求前暂记的句柄 ID，供中断核对。不能凭 STARTED 宣称绑定成功 |
| `workflow_steps.turn_id` | t1 | 完成步骤时引用本次已确认的执行记录，与会话编号独立 |

编号为简写。同一任务第二次提问沿用 wf-17 和 sdk-90，轮次变成 t2。唯一索引保护 `(harness_profile, external_session_id)`，同一配置下两张卡不能持有同一 SDK 会话。恢复失败时保留原绑定，不会另开空白会话。

### 两个适配器共用的流程

```mermaid
sequenceDiagram
    participant W as Worker
    participant A as AgentExecutor 适配器
    participant J as ExecutionJournal
    participant S as SDK
    W->>A: execute(run, step, prompt)
    Note over A,S: DeepSeek 启动子进程时注入 DSH_PERMISSION_MODE
    alt external_session_id 为空
        A->>S: start_session()，不提供会话号
    else 已绑定 sdk-90
        A->>S: resume_session(sdk-90)
    end
    S-->>A: session.id = sdk-90
    A->>J: begin，校验配置和租约，登记 STARTED
    Note over J: 首轮的 external_session_id 仍为空
    A->>J: check_before_input 再次复核租约
    A->>S: session.run(prompt)
    alt 得到匹配的完整回答
        S-->>A: RunResult
        A->>A: 在写事务外核验本步候选提交
        A->>J: complete，重新检查执行权和句柄编号
        Note over J: 同一事务写 COMPLETED 和可用引用，首次绑定 sdk-90
        A-->>W: AgentResult
        W->>W: 核对候选并提交步骤结果
    else 已登记，输入后未取得可信回执
        A-->>W: AttemptInterrupted
        W->>J: 用最终有效票据提交失败证据
    else 登记冲突或失租
        A-->>W: ExecutionInterrupted
        Note over W,J: 不覆盖正式绑定，不自动重放
    end
```

[自研适配器](../src/agent_workflow/workflow/execution/executor.py) 与 [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 只向 Worker 返回 `AgentResult`。两者都保留调用时的 `invocation_id`。成功后，自研把真实轮次写入 `turn_id`，DeepSeek 把追踪号作为 `turn_id`，并将仅在会话内有效的数字轮次存为 `external_turn`。权限在 SDK 创建或恢复会话时确定。只有业务回答通过校验后才确认绑定。

[执行日志](../src/agent_workflow/workflow/persistence/turn_store.py)负责两段短事务。模型和工具运行时不占用工作流写锁。`complete` 不推进状态机版本，`finish` 仍要核对租约、任务版本、步骤、epoch、轮次和 SDK 会话。后续验收只认可独立核实的 Git 候选。SDK 完成一次问答与验收通过是两个事实。

## 4. 对照两个官方 Python SDK

### DeepSeek Harness

你提供的 [client.py](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/src/deepseek_harness/client.py) 是底层 `HarnessClient`，处理子进程、JSON-RPC、通知和请求。一般任务接入优先看 [api.py 的 DeepSeekHarness 和 Session](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/src/deepseek_harness/api.py) 及 [Python SDK 使用说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md)。

| 场景 | 适配器需要知道的接口 |
| --- | --- |
| 安装和启动 | [deepseek-harness-sdk](https://pypi.org/project/deepseek-harness-sdk/) 提供 `deepseek_harness`。显式指定 `dsh_home` 或 `DSH_HOME`，`cwd` 指向该任务工作区 |
| 首次执行 | `harness.start_session(...)` 后对 Session 调用 `run(...)`，或使用 `harness.run(...)`。保存实际会话 ID |
| 重启后修复 | 复用同一份持久目录和工作区，使用 `harness.resume_session(saved_id)` 恢复，再对返回的 Session 调用 `run(...)` |
| 读取结果 | `RunResult` 提供 `session_id`、`final_response` 和 `finish_reason` 等信息。文本可能为空，检查实际终止结果 |

DeepSeek 支持在创建时指定 ID。本项目统一由 SDK 分配新 ID，后续显式恢复，因为仅给 `start_session` 指定同一个 ID 不能保证加载历史。恢复失败时应把原因交给工作流，避免自动另开会话。SDK 支持原生命令，向它传入经过应用组装的任务描述，避免将不可信的首段输入直接解释成命令。详见 [SDK 的会话恢复和命令说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md#run-text-and-commands)。

### Codex SDK

[Codex SDK 的 Python 文档](https://learn.chatgpt.com/zh-Hans/docs/codex-sdk#python-%E5%BA%93) 描述了对本地 Codex app-server 的控制。Python 包是 [openai-codex](https://pypi.org/project/openai-codex/)，导入名 `openai_codex`。当前 Worker 是同步的，可以从 `Codex` 开始。

| 场景 | 适配器需要知道的接口 |
| --- | --- |
| 首次执行 | 在授权工作区中 `codex.thread_start(...)`，取 `thread.id`，调用 `thread.run(prompt)` 成功后再绑定 |
| 本进程继续 | 复用同一个 Thread 再调用 `run` |
| 重启后修复 | 在能读取同一份 Codex 本地状态的环境中调用 `codex.thread_resume(thread_id)` |
| 读取结果 | 读取 `result.final_response`，另行核对本步骤实际产生的代码变更 |

按任务选择合适的沙箱，先用只读任务验证集成，再给代码修改任务授权隔离的工作区。参考 [线程恢复](https://learn.chatgpt.com/docs/codex-sdk#continue-and-resume-a-thread) 和 [沙箱选项](https://learn.chatgpt.com/docs/codex-sdk#sandbox-presets)。SDK 请求的工具执行授权和看板里的 PR 审批分属两个环节，不能互相替代。

## 5. 一个配置入口，两个选择维度

[工作流配置](../config/application.toml) 的 `harness.default_profile` 选择新任务的执行器。默认 `ds_v1`。[Harness 配置](../../agent-harness/config/application.toml) 的 `model.provider` 只选择自研 SDK 使用的模型。两者都可以使用 DeepSeek，但执行工具和管理历史的代码完全不同。

| 配置名 | Worker 事先装配的对象 | 依赖 |
| --- | --- | --- |
| `ds_v1` | [DeepSeekHarnessExecutor](../src/agent_workflow/adapters/deepseek.py) | 官方 `deepseek-harness-sdk==0.3.0rc2` 及其同版本运行时 |
| `local_v1` | [EngineAgentExecutor](../src/agent_workflow/workflow/execution/executor.py) | 工作区 `agent-harness`，已接入自研 SDK |
| Codex | 设计预留 | 当前未注册，未知后端启动时报错 |

[配置加载器](../src/agent_workflow/config.py) 读取部署设置。[工厂](../src/agent_workflow/bootstrap.py) 在领取前实例化一种适配器。不同执行配置可分别启动一个 Worker。创建事务将配置名保存到工单，重发请求复用原绑定。`next_step` 与 `claim` 使用相同的配置过滤条件。一个实例只会领自己支持的工单。更改默认值不会迁移旧会话。不兼容的配置请使用新名字，旧任务完成前保留其目录和旧配置。

<a id="health"></a>

### 5.1 执行器的生命周期

[AgentExecutor 协议](../src/agent_workflow/workflow/execution/contracts.py) 让 [Worker](../src/agent_workflow/workflow/scheduling/runner.py) 只关心四个操作。Worker 启动时尚未领到任务，无法确定该用哪张卡的目录。因此要区分**初始化执行器**和**初始化某张卡的 Harness**。

| 操作 | 时机 | 作用 |
| --- | --- | --- |
| `initialize()` | Worker 启动，每个执行器一次，可重复调用 | 官方版解析随包运行时，准备并检查根目录。自研版确认使用可持久化的独立会话库。初始化错误会阻止调度 |
| `health_check()` | 主动检查，或发现候选之后 | 返回 `HealthCheckResult(healthy, message)`。只检查可用性，不创建业务会话 |
| `execute(run, step, prompt=...)` | 已取得租约，允许执行 | 为这张卡创建或恢复会话，登记尝试并提交业务输入。成功返回 `AgentResult` |
| `close()` | `main` 的 `finally` | 保证退出时走清理入口。现有适配器已在每次执行结束时关闭子进程或连接，没有额外常驻资源 |

```mermaid
flowchart TD
    Start{"启动模式"} -->|仅检查模型| Init
    Start -->|正常运行或仅检查数据库| DB{"工作流数据库预检"}
    DB -->|失败| DbExit["退出 1，不初始化执行器"]
    DB -->|通过且仅检查数据库| Healthy["退出 0，不领取任务"]
    DB -->|通过且正常运行| Init
    Init["选 profile → initialize"] --> Mode{"仅检查 --check？"}
    Mode -->|是| Manual["强制 health_check，输出结果，成功退出 0，失败退出 1"]
    Mode -->|否| Read["next_step，读完即释放连接"]
    Read -->|无候选| End["返回 WorkerOutcome"]
    Read -->|有候选| Retry{"人工重排的步骤？"}
    Retry -->|是，强制刷新| Check
    Retry -->|否| Auto{"health_check_enabled？"}
    Auto -->|否| Lock
    Auto -->|是| Cache{"同一执行器的检查结果仍有效？"}
    Cache -->|是| OK
    Cache -->|否| Check["GET /models，精确匹配 id 并缓存结论"]
    Check --> OK{"healthy？"}
    OK -->|否| Error["抛出 ExecutorUnavailableError"]
    Error --> Close
    OK -->|是| Lock["重新取时，claim 在写事务中复查"]
    Lock -->|竞争失败| End
    Lock -->|领取成功| Exec["核验快照、启动心跳、处理步骤、提交结果"]
    Exec --> End
    End --> Close["finally 调用 close"]
    Manual --> Close
    Close -->|健康检查失败| Exit["命令退出 1"]
```

### 5.2 权限从哪里来

下面是 [application.toml](../config/application.toml) 中 `[harness.profiles.ds_v1]` 的部分配置。模型、目录和超时沿用该节其他字段。

```toml
permission_mode = "read-only"
health_check_enabled = true
health_check_interval = 60
```

1. [配置加载器](../src/agent_workflow/config.py) 将权限解析成 `PermissionMode`，允许 `read-only` 和 `workspace-write`。省略时默认只读。未知模式在启动时被拒绝。`local_v1` 有独立的检查开关和间隔，自研工具的授权不走官方权限预设。
2. [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 为每张卡选择专属的 `dsh_home` 和 `cwd`。构造 `DeepSeekHarness` 时传入 `env={"DSH_PERMISSION_MODE": mode}`，只影响本次 SDK 子进程。首次直接 `start_session()`。已有会话可能保存着旧预设，因此恢复使用 `resume_session(external_session_id, {"permission_mode": mode})`。
3. 取得句柄后执行 `begin → check_before_input → session.run(prompt) → complete`。发送前失去执行权就停止。每次业务尝试只提交一次任务输入，取消单独的权限命令。SDK 内部可以多次调用模型和工具。会话号、结束原因 `completed` 和非空正文都通过检查后才确认结果。

只读适合分析任务。需要写文件时，先为任务准备隔离的代码副本，再启用 `workspace-write`。目录默认是空的，授权写入不会自动检出仓库、生成提交或批准 PR。任务保存的是配置名，原地提高该配置权限会影响后续恢复的会话。建议给可写任务分配新配置名，保留旧配置供原任务使用。

对应官方 SDK 版本 `0.3.0rc2` 的[运行时配置](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/bundle/base/cordis.patch.yml)、[权限预设](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/interaction/permission-presets/README.md)和 [Python 接口](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/python/sdk/src/deepseek_harness/api.py)可用于对照升级时的行为。

### 5.3 领取前能确认什么

从 `agent-workflow/` 目录执行以下任一命令。`--check` 即使关闭自动检查也会主动探测，不读取任务队列，不登记执行尝试。

```sh
./infra/start.sh worker --profile ds_v1 --check
./infra/start.sh worker --profile local_v1 --check
```

- 官方版使用 `DEEPSEEK_API_KEY` 和 `DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）。[探测代码](../src/agent_workflow/workflow/execution/health.py) 带认证请求 [GET /models](https://api-docs.deepseek.com/zh-cn/api/list-models/)，HTTP 超时参数最多 5 秒，禁止跳转。不会发送测试提问。缺密钥、401、403、429、超时、空模型列表或响应格式异常都会失败，诊断不输出密钥和响应正文。
- 检查要求配置的 `model` 精确匹配 `data[].id`，包括大小写。请使用模型 ID（例如 `deepseek-flash`），不要填写模型展示名。未匹配会列出最多五个可用编号并在领取前报错。列表匹配仍无法保证推理权限和额度。执行后遇到配置拒绝，见[手动重试](execution-journal.md#manual-retry)。
- 自研版检查会话库文件，再按自研 SDK 的模型配置探测服务。注入测试模型时跳过外部网络，当前尚未实现的 OpenAI 适配器会返回不可用。
- `HealthMonitor` 使用单调时钟。同一个 Runner 在 0 秒检查失败，第 10 秒再次遇到候选时 `ensure_ready` 从缓存抛出相同原因的异常，第 60 秒可以再次检查。成功结果也按相同间隔复用。没有后台探测线程。当前命令每次只处理一步，重新启动进程会重新检查。关闭自动探测只影响普通调度。人工重排强制重新探测，网关必须提供匹配的模型列表。
- 检查时尚未取得执行权。`ensure_ready` 失败时单步命令与 `--check` 均退出 1。常驻循环只对限流、网络超时和指定的临时服务故障等退避，认证失败直接向上抛出。参见[调度结果与异常](workflow-worker.md#outcomes)。检查失败不改 `owner`、`epoch` 或步骤状态，也不消耗尝试次数。其他 Worker 可能在检查期间领取任务，需要 `claim` 重新核验。领取后仍靠心跳、[执行日志](execution-journal.md)和 `finish` 处理执行中断。

可从[权限与会话测试](../tests/workflow/test_harness.py)、[健康检查测试](../tests/workflow/test_health.py)和[官方 SDK 本地回放](../tests/workflow/runtime_lab.py)核对上述行为。

## 6. 核对一次首次执行与修复

| 时刻 | 任务 session_id | 任务 external_session_id | 执行记录 | 可从哪里恢复 |
| --- | --- | --- | --- | --- |
| 首次入队 | wf-17 | NULL | 无 | 尚无对话 |
| 首次发送前 | wf-17 | NULL | execute-1，STARTED，sdk-90 | 结果未确认，先核查 |
| 业务回答成功 | wf-17 | sdk-90 | execute-1，COMPLETED，t1 | SDK 的 sdk-90 |
| 修复步骤启动 | wf-17 | sdk-90 | execute-2，STARTED，sdk-90 | 只允许恢复 sdk-90 |
| 修复回答成功 | wf-17 | sdk-90 | execute-2，COMPLETED，t2 | 同一会话多了一轮 |

```sql
SELECT r.run_id, r.harness_profile, r.session_id, r.external_session_id,
       t.step_id, t.attempt_no, t.epoch, t.invocation_id, t.sdk_session_id,
       t.status, t.turn_id, t.external_turn, t.error_code, t.error_message
FROM workflow_runs AS r
LEFT JOIN workflow_agent_turns AS t ON t.run_id = r.run_id
WHERE r.run_id = 17
ORDER BY t.step_id, t.attempt_no;
```

- SDK 已保存、日志尚为 STARTED 时，按 `sdk_session_id` 和原工作目录核实上次调用。会话库和工作流库不共享事务，不能把缺少回执当成没有执行。
- 已有 COMPLETED 而步骤尚未提交时，保留绑定与凭据。Worker 通过[采纳旧回执](execution-journal.md#adoption)补交已独立核实的结果，证据不足时暂停，不自动重发。
- 首次使用时执行 `../.venv/bin/python infra/init_db.py` 初始化任务库。未绑定任务不会自动重发。见[执行日志与恢复步骤](execution-journal.md)。
- 练习入口见[下一步](next-steps.md)。[本地两轮测试](../tests/workflow/executor_lab.py) 在临时库构造修复步骤。[官方 SDK 回放](../tests/workflow/runtime_lab.py) 另启进程恢复会话。自动创建修复步骤、受控 Git 写入和 PR 交付仍需实现。
