# Agent Demo

[中文](#中文) · [English](#english) · [下一步手写练习](agent-workflow/docs/next-steps.md)

## 中文

这个仓库用一张任务卡串起 Python Agent 的两层工作。**Workflow 管任务，Harness 管对话**。你可以从看板提交任务，也可以单独运行引擎，观察模型怎样选择工具、保存会话和裁剪上下文。

| 子项目 | 主要入口 | 配置和数据 |
| --- | --- | --- |
| [agent-workflow · 工作流](agent-workflow/README.md) | FastAPI、Worker、状态机和 SDK 适配器 | [配置](agent-workflow/config/application.toml) · [8 张工作流表](agent-workflow/sql/schema.sql) · `agent-workflow/data/workflow.sqlite3` |
| [agent-harness · 自研引擎](agent-harness/README.md) | `engine.run`、模型、工具、上下文与 SDK | [配置](agent-harness/config/application.toml) · [3 张会话表](agent-harness/sql/schema.sql) · `agent-harness/data/sessions.sqlite3` |
| [agent-web · 任务看板](agent-web/README.md) | 创建任务、看板和详情弹窗 | [通过 HTTP 访问工作流](agent-web/docs/architecture.md) |

```mermaid
flowchart LR
    UI[agent-web] -->|提交与查询| API[FastAPI]
    API --> Q[(workflow.sqlite3)]
    Worker <-->|领取步骤和保存结果| Q
    Worker -->|ds_v1 默认| DS[官方 DeepSeek Harness]
    Worker --> Git[隔离工作区与 Git 缓存]
    Git --> V[独立验收]
    V -->|通过后核对| PR[GitHub 草稿 PR]
    DS --> Home[agent-workflow/data/dsh]
    Worker -->|local_v1| SDK[自研 HarnessSession]
    SDK --> Loop[engine.run]
    CLI[Harness 命令行] --> Loop
    Loop <-->|SessionManager| S[(sessions.sqlite3)]
```

看板提交完整 Git 地址、目标分支和任务要求。工作流用一个 `session_id` 追踪整张卡，开发、编写测试和修复各自使用独立 SDK 会话和隔离目录，靠 Git 提交与报告交接。验收通过后 Worker 自动创建草稿 PR，回读确认后标记完成。详见[自动交付配置与流程图](agent-workflow/docs/automated-development.md)。

### 第一次运行

从仓库根目录执行。两个 Python 包使用一个 uv 工作区管理依赖，各自维护 `config/`、`sql/`、`data/` 和 `infra/`。只用看板和官方 SDK 时可以跳过 Harness 建库。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
.venv/bin/python agent-workflow/infra/init_db.py
.venv/bin/python agent-harness/infra/init_db.py
./agent-workflow/infra/start.sh
```

打开 [FastAPI 文档](http://127.0.0.1:8000/docs)，另开终端按 [看板说明](agent-web/README.md) 启动前端。默认只启动 API。真实运行 Worker 前先确认允许的仓库、Git 与 GitHub CLI 权限及模型费用。

| 目标 | 从仓库根目录执行 |
| --- | --- |
| 自研引擎命令行帮助 | `./agent-harness/infra/start.sh` |
| 用已配置模型提问 | `./agent-harness/infra/start.sh --session-id study "你好"` |
| 处理队列中的一个步骤 | `./agent-workflow/infra/start.sh worker` |
| 持续执行队列，验收通过后创建草稿 PR | `./agent-workflow/infra/start.sh worker --watch` |
| 跑两个项目的离线回归 | `./agent-harness/infra/test.sh` 和 `./agent-workflow/infra/test.sh` |
| 分别运行全部测试，含手写练习 | `./agent-harness/infra/test.sh --all` 和 `./agent-workflow/infra/test.sh --all` |

工作流回归会启动官方 SDK 子进程和本机回放服务，无需付费密钥。`--all` 还会执行 `*_lab.py` 中的测试，未完成的练习会如实返回失败。详见[测试索引](agent-workflow/tests/README.md)和[接入说明](agent-workflow/docs/workflow-harness.md)。

### 从一次磁盘查询读懂循环

在[离线回放](agent-harness/tests/models/test_deepseek_loop.py)里，用户只问了一次“磁盘还剩多少？”，模型收到了两次请求。

| 步骤 | 模型收到的消息 | 返回值与引擎动作 |
| --- | --- | --- |
| 第一次请求 | 用户问题 | 模型返回 `Call`，引擎按名称找到并执行 `get_disk_space` |
| 第二次请求 | 用户问题、助手的工具调用、带相同 `call_id` 的工具结果 | 模型返回 `Answer`，引擎记录答案并结束本轮 |

这四条消息共用一个 `turn_id`。继续提问时沿用同一个 `session_id`，引擎为新问题生成新的 `turn_id`。工具可以在一轮内多次调用，每次调用都有独立的 `call_id`。

### 从哪里开始读

| 想弄明白的问题 | 源码 | 学习笔记 |
| --- | --- | --- |
| 谁决定继续执行还是结束？ | [核心循环](agent-harness/src/agent_harness/engine.py) · [消息与决策](agent-harness/src/agent_harness/contracts.py) | [手写教程](agent-harness/docs/tutorial.md) · [循环图解](agent-harness/docs/agent-loop.md) |
| 模型如何请求本地函数？ | [DeepSeek 适配器](agent-harness/src/agent_harness/models/deepseek.py) · [工具注册](agent-harness/src/agent_harness/tools/bootstrap.py) | [工具路由](agent-harness/docs/deepseek-harness-tool-routing.md) |
| 下一次提问如何接上历史？ | [会话管理](agent-harness/src/agent_harness/session/manager.py) · [SQLite 存储](agent-harness/src/agent_harness/session/sqllite/store.py) | [会话生命周期与增量保存](agent-harness/docs/python-session-manager.md) |
| 输入太长时保留哪些消息？ | [上下文管理](agent-harness/src/agent_harness/context/manager.py) · [滑动窗口](agent-harness/src/agent_harness/context/window.py) | [Token 计量](agent-harness/docs/token-meter.md) · [上下文预算](agent-harness/docs/context-manager.md) |

## English

[Agent Workflow](agent-workflow/README.md) runs the task API and a one-step worker. [Agent Harness](agent-harness/README.md) contains the Python agent loop, tools, context policies and session store. [Agent Web](agent-web/README.md) talks to the API. Both Python packages use the same uv workspace. Each owns its configuration, SQL schema, data directory and scripts.

Run the setup commands above from the repository root. Workflow stores tasks in `agent-workflow/data/workflow.sqlite3`. The local engine uses `agent-harness/data/sessions.sqlite3`. Configure a shared workspace root and trusted GitHub URLs in [application.toml](agent-workflow/config/application.toml). The default `ds_v1` worker uses separate SDK sessions and checkouts for development, tests and repairs. After independent Python verification, it publishes the verified commit and confirms a draft PR. The task ends there. See the [delivery guide](agent-workflow/docs/automated-development.md).

Run each package’s `infra/test.sh` for offline regression tests. Add `--all` to include unfinished exercises. Live prompts and worker jobs may incur API charges.

### Trace a disk space query

In the [offline replay](agent-harness/tests/models/test_deepseek_loop.py), a single question about free disk space leads to two model requests.

| Step | What the model receives | What happens next |
| --- | --- | --- |
| First request | The user's question | The model returns a `Call`. The engine looks up and runs `get_disk_space`. |
| Second request | The question, the assistant's tool call, and the tool result with the matching `call_id` | The model returns an `Answer`. The engine records it and ends the turn. |

All four messages share a `turn_id`. A follow-up question gets a new `turn_id` under the same `session_id`. Each tool call within a turn gets its own `call_id`.

### Where to read next

The walkthroughs linked below are in Chinese.

| Question | Source | Walkthrough |
| --- | --- | --- |
| When does the loop stop? | [Engine](agent-harness/src/agent_harness/engine.py) · [Messages and decisions](agent-harness/src/agent_harness/contracts.py) | [Tutorial](agent-harness/docs/tutorial.md) · [Loop diagrams](agent-harness/docs/agent-loop.md) |
| How does the model request a local function? | [DeepSeek adapter](agent-harness/src/agent_harness/models/deepseek.py) · [Tool registration](agent-harness/src/agent_harness/tools/bootstrap.py) | [Tool routing](agent-harness/docs/deepseek-harness-tool-routing.md) |
| How does the next turn recover history? | [Session manager](agent-harness/src/agent_harness/session/manager.py) · [SQLite store](agent-harness/src/agent_harness/session/sqllite/store.py) | [Session lifecycle and incremental writes](agent-harness/docs/python-session-manager.md) |
| Which messages fit in the next request? | [Context manager](agent-harness/src/agent_harness/context/manager.py) · [Sliding window](agent-harness/src/agent_harness/context/window.py) | [Token counting](agent-harness/docs/token-meter.md) · [Context budgets](agent-harness/docs/context-manager.md) |

The engine runs synchronously and handles one local tool call per model decision. The DeepSeek adapter is ready to use. OpenAI's `decide()`, history summaries, and long-term memory remain exercises. See the [package guide](agent-harness/README.md), [architecture notes](agent-harness/docs/architecture.md), and [configuration](agent-harness/config/application.toml).
