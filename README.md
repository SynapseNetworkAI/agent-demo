# Agent Demo

[中文](#中文) · [English](#english) · [任务看板](agent-workflow-web/README.md) · [工作流](agent-workflow/README.md) · [自研引擎](local-harness/README.md) · [RAG 学习计划](agent-rag/docs/learning-plan.md) · [逐单元评测](agent-rag/docs/evaluation-guide.md) · [公共 SDK](agent-harness/README.md) · [测试索引](agent-workflow/tests/README.md) · [单任务成本报告](agent-workflow/docs/metering.md)

## 中文

提交一张任务卡，Worker 就能在隔离目录中开发、补测试、运行独立验收，最后向 GitHub 提交草稿 PR。**只有远端 PR 的提交与验收通过的版本一致，工单才进入 `READY`。** 到这里自动流程结束，合并由仓库维护者决定。

学习检索与问答，从 [RAG 第一小时](agent-rag/README.md#第一小时)开始。想看任务怎样流转，从 [DefaultWorkflowRunner.run_once](agent-workflow/src/agent_workflow/workflow/scheduling/runner.py) 开始。想看一次提问怎样触发工具调用，从 [engine.run](local-harness/src/agent_harness/engine.py) 开始。默认交付流程使用官方 DeepSeek Harness，自研引擎可以单独运行。

### 一张任务卡如何变成 PR

```mermaid
flowchart TD
    A["看板提交需求、验收条件、Git 地址和目标分支"] --> B["FastAPI 入队，Worker 领取步骤"]
    B --> C["开发 Agent 修改业务代码"]
    C --> D["测试 Agent 基于开发提交新增测试"]
    D --> E{"独立检出候选提交并运行 unittest"}
    E -->|通过| F["推送已验证的提交，创建草稿 PR"]
    E -->|断言失败且有修复次数| G["修复 Agent 保留测试，修改业务代码"]
    G --> E
    E -->|证据不足| H{"还有重验次数？"}
    H -->|有| E
    H -->|无| I["BLOCKED，查看失败原因"]
    E -->|修复次数耗尽| I
    F --> J{"已确认 PR 与候选提交一致？"}
    J -->|是| K["READY，展示 PR 链接"]
    J -->|结果未知| L["只查询原操作，避免重复创建"]
    L -->|核对成功| K
    L -->|冲突或核对次数耗尽| I
```

开发、写测试和修复分别使用独立的 SDK 会话和工作副本，靠 Git 提交与验收报告交接。Agent 编辑文件，Worker 负责 Git 操作。当前验收器运行 Python `unittest`，要求实际执行有效的新增测试。详见[自动交付设计](agent-workflow/docs/automated-development.md)。

### 五个子项目如何协作

| 子项目 | 职责 | 配置与数据 |
| --- | --- | --- |
| [agent-workflow-web](agent-workflow-web/README.md) | React 看板、提交任务、查看消息和手动重试 | [Vite 代理](agent-workflow-web/vite.config.ts) 转发到 FastAPI |
| [agent-workflow](agent-workflow/README.md) | FastAPI、SQLite 队列、Worker、验收与 GitHub 交付 | [配置](agent-workflow/config/application.toml) · [工作流表](agent-workflow/sql/schema.sql) · [统一数据目录](agent-workflow/README.md#data-root) `~/.agent_workflow/data/` |
| [agent-rag](agent-rag/README.md) | 文档检索、引用、拒答、评测和 Agentic RAG 手写练习 | [配置](agent-rag/config/application.toml) · [20 道示例题](agent-rag/examples/questions.csv) · [链路图](agent-rag/docs/architecture.md) |
| [agent-harness](agent-harness/README.md) | 文本与会话调用、供应商适配、计量、计价和诊断 | [接入方案与时序图](agent-harness/docs/architecture.md) · 由应用注入配置和存储 |
| [local-harness](local-harness/README.md) | Python SDK、Agent Loop、工具、上下文与持久会话 | [配置](local-harness/config/application.toml) · [会话表](local-harness/sql/schema.sql) · `data/sessions.sqlite3` |

四个 Python 包共用一个 uv 工作区。公共包导入名为 `agent_harness_sdk`，自研引擎沿用 `agent_harness`。Workflow 通过 `HarnessExecutor` 调用公共会话接口，RAG 只装配无工具文本客户端。两个应用按版本共用价目，独立保存数据。`~` 表示服务用户的主目录，其他相对路径以各子项目为基准。配置、数据、SQL 和启动脚本各自独立。

<details>
<summary>展开架构图，查看任务、执行凭据和对话分别存在哪里</summary>

```mermaid
flowchart LR
    UI["agent-workflow-web"] -->|提交、查询、重试| API["FastAPI"]
    API <-->|任务与执行凭据| DB[("workflow.sqlite3")]
    W["Worker"] <-->|领取、续租、提交结果| DB
    W --> G["Git 工作区、独立验收、GitHub"]
    W --> E["HarnessExecutor"]
    E -->|会话调用| H["agent-harness 公共 SDK"]
    R["agent-rag"] -->|无工具文本调用| H
    H -->|rag_readonly| T["Chat Completions"]
    H -->|codex_v1 可选| CX["Codex 线程"]
    H -->|ds_v1| DS["官方 DeepSeek Harness"]
    DS --> ARC["DeepSeek 会话归档"]
    H -->|local_v1| SDK["自研 AgentHarness"]
    SDK --> Engine["engine.run"]
    Engine <-->|SessionManager| Sessions[("sessions.sqlite3")]
    API -->|按步骤查消息| Reader["读取与脱敏"]
    Reader -->|只读线程| CX
    Reader -->|解析归档| ARC
    Reader -->|SDK 只读查询| Sessions
```

</details>

### 快速开始

以下命令都从仓库根目录开始。使用 Python 3.12、uv 和 Git。启动看板还需要 Node.js 22 和 npm。

只学习 RAG 时，按[安装说明](agent-rag/README.md#现在能跑什么)准备根目录的 `.venv`，执行 `./agent-rag/infra/start.sh check` 校验资料，再执行 `./agent-rag/infra/test.sh`。做[本地 BGE 练习](agent-rag/README.md#本地-bge-手写练习)时运行 `./agent-rag/infra/setup_bge.sh`，复用同一环境的 PyTorch 和 Transformers 5。无需启动看板或配置模型密钥。

从检索走到 Agentic RAG，先看 [四阶段八讲实战笔记](agent-rag/docs/apemind-course.md)，再用 [q15 逐步验收](agent-rag/docs/evaluation-guide.md#用-q15-手算一次) 和 [中文论文研读版](agent-rag/docs/ApeMind-Retriever-vs-Tool-Budget-zh-CN.pdf) 比较检索质量与工具预算。资料来源为 ApeMind [实战课](https://apemind.ai/docs/course/index.html)、[切分指南](https://apemind.ai/docs/guide/chunk-boundaries.html)、[问答集指南](https://apemind.ai/docs/guide/datasets.html) 和 Yu、Dai 的 [英文技术报告](https://apemind.ai/papers/apemind-retriever-vs-tool-budget.pdf)。

**1. 安装依赖，离线跑通一次交付**

```sh
uv sync --locked --all-packages --all-extras --python 3.12
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_automated_delivery.DeliveryTests.test_full_flow_verified_head_and_one_pr -v)
```

[这个测试](agent-workflow/tests/workflow/test_automated_delivery.py)使用临时 Git 仓库和 SQLite，走过一次测试失败、修复和再次验收。模型与 GitHub 请求由测试夹具替代，无需密钥，也不会向远端写入。

**2. 启动 API 和看板**

首次运行在终端 A 离线建表并启动 API。建库只需在首次使用时执行。

```sh
.venv/bin/python agent-workflow/infra/init_db.py
./agent-workflow/infra/start.sh api
```

在终端 B 启动[前端](agent-workflow-web/README.md#启动)。没有安装依赖时脚本会自动运行 `npm ci`。

```sh
./agent-workflow-web/infra/start.sh
```

打开[本地看板](http://127.0.0.1:5173/) 或 [FastAPI 文档](http://127.0.0.1:8000/docs)。只运行这两个服务时，提交的任务会留在「待执行」。当前版本使用固定本地身份，请只绑定回环地址。

**3. 运行真实 Worker**

先检查 [agent-workflow/config/application.toml](agent-workflow/config/application.toml)。`workflow.data_root` 默认是 `~/.agent_workflow/data`，统一存放任务库 `workflow.sqlite3`、工作区 `workspace/` 和 DeepSeek 会话 `dsh/`。API 和 Worker 必须指向同一目录。目录说明见[工作流配置](agent-workflow/README.md#data-root)。在 `workflow.repositories` 中只登记受信任且有权写入的 GitHub 仓库。修改配置后重启 API 和 Worker。

在终端 C 设置 `DEEPSEEK_API_KEY`，确认本机 Git 凭据可推送、GitHub CLI 已登录，并按[验收环境说明](agent-workflow/README.md#verification)准备系统沙箱或 Docker 镜像。以下三条命令只检查环境。

```sh
./agent-workflow/infra/start.sh worker --check-db
./agent-workflow/infra/start.sh worker --profile ds_v1 --check
gh auth status --hostname github.com
```

**以下命令会处理真实队列。** 任务内容和相关源码可能发给模型服务并产生费用。目标分支缺失时，Worker 会在开发前尝试从远端 `master` 创建，找不到 `master` 时改用 `main`。验收通过后再发布任务分支和草稿 PR。

```sh
# 单步调试，最多处理一个候选步骤
./agent-workflow/infra/start.sh worker --profile ds_v1

# 或持续轮询该配置的所有任务，按 Ctrl+C 停止
./agent-workflow/infra/start.sh worker --profile ds_v1 --watch
```

### 从看板排查任务

| 现象 | 检查位置 |
| --- | --- |
| 提交后停在「待执行」 | 确认 API 和 Worker 使用同一数据库，Worker 的 `--profile` 匹配提交时绑定的配置。单步命令执行后会退出 |
| 开发或写测试已经完成 | 展开「执行记录 → 查看本轮消息」。按步骤读取脱敏对话和工具往返，DeepSeek 归档读取需要 `zstd`。见[消息接口](agent-workflow/docs/fastapi-workflow.md#turn-messages) |
| Git 拉取失败或模型明确拒绝请求 | 排除故障后，在允许安全重做的卡片上点击「手动重试」。原步骤重新入队，保留任务编号、会话和失败记录。见[重试规则](agent-workflow/docs/execution-journal.md#manual-retry) |
| Agent 中断或 PR 创建结果不明 | 查看执行凭据和任务动态。结果不明的模型调用暂停核实，PR 由 Worker 核对原操作。见[租约与接管](agent-workflow/docs/workflow-recovery.md) |

### 单独运行自研引擎

只使用默认 `ds_v1` 的工作流可以跳过这一步。自研 SDK 和 CLI 读取 [local-harness/config/application.toml](local-harness/config/application.toml)，支持滑动窗口和增量摘要。`local_v1` 目前支持对话和本地磁盘查询，缺少自动开发所需的文件编辑工具。

```sh
.venv/bin/python local-harness/infra/init_db.py
./local-harness/infra/start.sh
# 配好模型密钥后，下面的提问会调用真实模型
./local-harness/infra/start.sh --session-id study "磁盘还剩多少？"
```

### 回归测试

```sh
./agent-harness/infra/test.sh
./agent-rag/infra/test.sh
./local-harness/infra/test.sh
./agent-workflow/infra/test.sh --all
(cd agent-workflow-web && npm test && npm run build)
(cd agent-workflow-web && npx playwright install chromium && npm run test:e2e)
```

Python 脚本省略 `--all` 时只跑默认回归。工作流测试会启动官方 SDK 和本机回放服务，浏览器测试会启动独立 API 和测试库。按功能定位用例见[测试索引](agent-workflow/tests/README.md)。

### 从一次磁盘查询读懂循环

在[离线回放](local-harness/tests/models/test_deepseek_loop.py)里，用户只问了一次“磁盘还剩多少？”，模型收到了两次请求。

| 步骤 | 模型收到的消息 | 返回值与引擎动作 |
| --- | --- | --- |
| 第一次请求 | 用户问题 | 模型返回 `Call`，引擎按名称找到并执行 `get_disk_space` |
| 第二次请求 | 用户问题、助手的工具调用、带相同 `call_id` 的工具结果 | 模型返回 `Answer`，引擎记录答案并结束本轮 |

这四条消息共用一个 `turn_id`。继续提问时沿用同一个 `session_id`，引擎为新问题生成新的 `turn_id`。工具可以在一轮内多次调用，每次调用都有独立的 `call_id`。

### 从哪里开始读

| 想弄明白的问题 | 源码 | 学习笔记 |
| --- | --- | --- |
| 谁决定继续执行还是结束？ | [核心循环](local-harness/src/agent_harness/engine.py) · [消息与决策](local-harness/src/agent_harness/contracts.py) | [手写教程](local-harness/docs/tutorial.md) · [循环图解](local-harness/docs/agent-loop.md) |
| 模型如何请求本地函数？ | [DeepSeek 适配器](local-harness/src/agent_harness/models/deepseek.py) · [工具注册](local-harness/src/agent_harness/tools/bootstrap.py) | [工具路由](local-harness/docs/deepseek-harness-tool-routing.md) |
| 下一次提问如何接上历史？ | [会话管理](local-harness/src/agent_harness/session/manager.py) · [SQLite 存储](local-harness/src/agent_harness/session/sqllite/store.py) | [会话生命周期与增量保存](local-harness/docs/python-session-manager.md) |
| 输入太长时保留哪些消息？ | [上下文管理](local-harness/src/agent_harness/context/manager.py) · [滑动窗口](local-harness/src/agent_harness/context/window.py) | [Token 计量](local-harness/docs/token-meter.md) · [上下文预算](local-harness/docs/context-manager.md) |

## English

[Agent Workflow Web](agent-workflow-web/README.md) sends tasks to [Agent Workflow](agent-workflow/README.md). A Worker claims one step at a time from SQLite. The default `ds_v1` profile uses the official DeepSeek Harness in separate sessions and checkouts for development, test writing and repairs. The Worker runs Python `unittest` against the candidate commit, publishes the verified version and checks the draft PR on GitHub. `READY` means the PR was confirmed. Merging remains a maintainer decision.

[Agent RAG](agent-rag/README.md) is a hands-on retrieval and evaluation lab. The [course notes](agent-rag/docs/apemind-course.md) and [evaluation guide](agent-rag/docs/evaluation-guide.md) map [ApeMind’s course](https://apemind.ai/docs/course/index.html) to the local exercises. Run `./agent-rag/infra/start.sh check` to validate its offline examples. [Agent Harness](agent-harness/README.md) provides shared contracts, capability routing and usage accounting. Workflow uses one session executor for DeepSeek Harness, the local engine and optional Codex. RAG uses a tool-free text client. Both consume the same versioned price catalog and keep separate stores.

For the local BGE exercises, run `./agent-rag/infra/setup_bge.sh` from the repository root. The script uses the workspace `.venv` for PyTorch and Transformers 5 and reuses local model files when available. Select the same `.venv/bin/python` in PyCharm.

[Local Harness](local-harness/README.md) provides a separate Python SDK and agent loop with local tools, session persistence, a sliding window and incremental summaries. The `local_v1` profile currently lacks the file-editing tools required for automated delivery. The OpenAI adapter's `decide()` and `generate_text()` are still exercises.

### Quick start

Use Python 3.12, uv, Git, Node.js 22 and npm. Run these commands from the repository root in two terminals. Applications own their configuration and storage. The shared SDK has no database.

```sh
# Terminal A — initialize the workflow database offline and start FastAPI
uv sync --locked --all-packages --all-extras --python 3.12
.venv/bin/python agent-workflow/infra/init_db.py
./agent-workflow/infra/start.sh api
```

```sh
# Terminal B — start the board
./agent-workflow-web/infra/start.sh
```

Open the [board](http://127.0.0.1:5173/) or [API docs](http://127.0.0.1:8000/docs). Keep both services on loopback. The API uses a fixed local identity. Submissions wait in the queue until a Worker runs.

Set `workflow.data_root` in [application.toml](agent-workflow/config/application.toml) for the API and Worker. It defaults to `~/.agent_workflow/data` and holds the task database, Git workspaces and DeepSeek archives. Use the same [data directory](agent-workflow/README.md#data-root) for both processes. Register trusted GitHub URLs in `workflow.repositories`. Restart the API and Worker after configuration changes. Set `DEEPSEEK_API_KEY`, check Git push access and GitHub CLI authentication, and prepare the [verification environment](agent-workflow/README.md#verification).

```sh
# Terminal C — check the database and model without claiming a task
./agent-workflow/infra/start.sh worker --check-db
./agent-workflow/infra/start.sh worker --profile ds_v1 --check
```

Run `./agent-workflow/infra/start.sh worker --profile ds_v1` for one step or append `--watch` to process the matching queue continuously. Live runs may send code to a paid model and write to GitHub. A missing target branch is created from remote `master` or, if absent, `main`. The Worker stops if neither exists. See the [delivery guide](agent-workflow/docs/automated-development.md).

The task dialog displays sanitized messages per execution turn. DeepSeek history requires access to the Worker’s archive and `zstd`. A missing transcript leaves the execution record intact. For a confirmed, retryable failure, manual retry queues the same step and preserves prior attempts. Uncertain PR writes are reconciled against the original operation.

Run each Python package’s `infra/test.sh --all` for the full offline suite. See the [web test instructions](agent-workflow-web/README.md) for browser tests.

### Trace a disk space query

In the [offline replay](local-harness/tests/models/test_deepseek_loop.py), a single question about free disk space leads to two model requests.

| Step | What the model receives | What happens next |
| --- | --- | --- |
| First request | The user's question | The model returns a `Call`. The engine looks up and runs `get_disk_space`. |
| Second request | The question, the assistant's tool call, and the tool result with the matching `call_id` | The model returns an `Answer`. The engine records it and ends the turn. |

All four messages share a `turn_id`. A follow-up question gets a new `turn_id` under the same `session_id`. Each tool call within a turn gets its own `call_id`.

### Where to read next

The walkthroughs linked below are in Chinese.

| Question | Source | Walkthrough |
| --- | --- | --- |
| When does the loop stop? | [Engine](local-harness/src/agent_harness/engine.py) · [Messages and decisions](local-harness/src/agent_harness/contracts.py) | [Tutorial](local-harness/docs/tutorial.md) · [Loop diagrams](local-harness/docs/agent-loop.md) |
| How does the model request a local function? | [DeepSeek adapter](local-harness/src/agent_harness/models/deepseek.py) · [Tool registration](local-harness/src/agent_harness/tools/bootstrap.py) | [Tool routing](local-harness/docs/deepseek-harness-tool-routing.md) |
| How does the next turn recover history? | [Session manager](local-harness/src/agent_harness/session/manager.py) · [SQLite store](local-harness/src/agent_harness/session/sqllite/store.py) | [Session lifecycle and incremental writes](local-harness/docs/python-session-manager.md) |
| Which messages fit in the next request? | [Context manager](local-harness/src/agent_harness/context/manager.py) · [Sliding window](local-harness/src/agent_harness/context/window.py) | [Token counting](local-harness/docs/token-meter.md) · [Context budgets](local-harness/docs/context-manager.md) |
