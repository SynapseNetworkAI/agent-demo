# agent-demo

[中文](#中文) · [English](#english)

## 中文

[AgentFlow 任务看板](agent-web/README.md) · [前端架构设计](agent-web/docs/architecture.md) · [界面实拍](agent-web/docs/ui-design.md) · [FastAPI 接口与工作流手写指南](agent-core/docs/fastapi-workflow.md)

**用 Python 从零手写一个能调用工具、延续会话、控制上下文长度的 Agent。** 核心循环在 [`engine.py`](agent-core/src/agent_core/engine.py) 的 `run()` 里。你可以在 `model.decide(request_history)` 打一个断点，逐次查看模型收到的消息。

### 从一次磁盘查询读懂循环

在[离线回放](agent-core/tests/models/test_deepseek_loop.py)里，用户只问了一次“磁盘还剩多少？”，模型收到了两次请求。

| 步骤 | 模型收到的消息 | 返回值与引擎动作 |
| --- | --- | --- |
| 第一次请求 | 用户问题 | 模型返回 `Call`，引擎按名称找到并执行 `get_disk_space` |
| 第二次请求 | 用户问题、助手的工具调用、带相同 `call_id` 的工具结果 | 模型返回 `Answer`，引擎记录答案并结束本轮 |

这四条消息共用一个 `turn_id`。继续提问时沿用同一个 `session_id`，引擎为新问题生成新的 `turn_id`。工具可以在一轮内多次调用，每次调用都有独立的 `call_id`。

### 先跑离线示例

准备 Python 3.11 或更高版本和 [uv](https://docs.astral.sh/uv/)。从仓库根目录执行以下命令。首次同步可能需要下载依赖，后面的测试无需 API 密钥。可在[测试索引](agent-core/tests/README.md)按类名查找用例。

```sh
cd agent-core
uv sync --locked
uv run --locked python -m unittest discover -s tests -k test_disk_round_trip -v
uv run --locked python -m agent_core.context.window
uv run --locked python -m unittest discover -s tests -v
```

第一项测试用[固定响应](agent-core/tests/fixtures/deepseek_disk.json)和模拟磁盘数据验证两次模型请求。窗口示例展示六种边界情况。留意“刚好保留后两轮”和“少 1 个 Token”两行，预算只差 1 个 Token 时，含工具调用的整轮消息会一起移出窗口。SQLite 中的原始记录会保留。

### 用 DeepSeek 继续一段对话

默认使用 SQLite。首次运行前在 `agent-core/` 离线执行[建表脚本](agent-core/sql/schema.sql)。已有数据库也可以重复执行以补齐缺失的表和索引。

```sh
mkdir -p data
sqlite3 -bail data/sessions-v2.sqlite3 < sql/schema.sql
```

在本地环境设置 `DEEPSEEK_API_KEY`，留在 `agent-core/` 目录运行。以下命令会向配置的服务发送问题和选中的历史，可能产生费用。

```sh
uv run --locked python -m agent_core.engine --session-id demo-01 "请记住我的项目叫星河。"
uv run --locked python -m agent_core.engine --session-id demo-01 "我的项目叫什么？"
```

要开始独立对话，请换一个未使用过的 ID。当前命令行省略 `--session-id` 时会复用固定的示例会话。默认配置将消息和工具结果以明文保存在本地 `agent-core/data/sessions-v2.sqlite3`。请勿提交数据库或密钥。

### 从哪里开始读

| 想弄明白的问题 | 源码 | 学习笔记 |
| --- | --- | --- |
| 谁决定继续执行还是结束？ | [核心循环](agent-core/src/agent_core/engine.py) · [消息与决策](agent-core/src/agent_core/contracts.py) | [手写教程](agent-core/docs/tutorial.md) · [循环图解](agent-core/docs/agent-loop.md) |
| 模型如何请求本地函数？ | [DeepSeek 适配器](agent-core/src/agent_core/models/deepseek.py) · [工具注册](agent-core/src/agent_core/tools/bootstrap.py) | [工具路由](agent-core/docs/deepseek-harness-tool-routing.md) |
| 下一次提问如何接上历史？ | [会话管理](agent-core/src/agent_core/session/manager.py) · [SQLite 存储](agent-core/src/agent_core/session/sqllite/store.py) | [会话生命周期与增量保存](agent-core/docs/python-session-manager.md) |
| 输入太长时保留哪些消息？ | [上下文管理](agent-core/src/agent_core/context/manager.py) · [滑动窗口](agent-core/src/agent_core/context/window.py) | [Token 计量](agent-core/docs/token-meter.md) · [上下文预算](agent-core/docs/context-manager.md) |

当前引擎同步执行，每次模型决策最多处理一次本地工具调用。DeepSeek 已接入，OpenAI 的 `decide()`、历史摘要和长期记忆留作练习。更多细节见[子项目说明](agent-core/readme.md)、[架构设计](agent-core/docs/architecture.md)和[配置文件](agent-core/config/application.toml)。

---

## English

[AgentFlow task board](agent-web/README.md) · [Frontend architecture](agent-web/docs/architecture.md) · [UI walkthrough](agent-web/docs/ui-design.md)

**Build a Python agent from scratch and follow each tool call, conversation turn, and context window.** Start with `run()` in [`engine.py`](agent-core/src/agent_core/engine.py). Set a breakpoint at `model.decide(request_history)` to inspect exactly what the model sees at each step.

### Trace a disk space query

In the [offline replay](agent-core/tests/models/test_deepseek_loop.py), a single question about free disk space leads to two model requests.

| Step | What the model receives | What happens next |
| --- | --- | --- |
| First request | The user's question | The model returns a `Call`. The engine looks up and runs `get_disk_space`. |
| Second request | The question, the assistant's tool call, and the tool result with the matching `call_id` | The model returns an `Answer`. The engine records it and ends the turn. |

All four messages share a `turn_id`. A follow-up question gets a new `turn_id` under the same `session_id`. Each tool call within a turn gets its own `call_id`.

### Run the offline examples

Use Python 3.11 or later and [uv](https://docs.astral.sh/uv/). Start at the repository root. The initial sync may download dependencies. The tests run without an API key. Use the [test index](agent-core/tests/README.md) to find a class or run a single package.

```sh
cd agent-core
uv sync --locked
uv run --locked python -m unittest discover -s tests -k test_disk_round_trip -v
uv run --locked python -m agent_core.context.window
uv run --locked python -m unittest discover -s tests -v
```

The first test checks both requests using [recorded responses](agent-core/tests/fixtures/deepseek_disk.json) and simulated disk usage. The window demo runs six cases. Compare the second and third cases to see how reducing the budget by one token drops the entire turn containing the tool call. The stored conversation stays intact.

### Continue a conversation with DeepSeek

Initialize the default SQLite database offline from `agent-core/` before the first run. You can rerun the [schema script](agent-core/sql/schema.sql) to add missing tables and indexes.

```sh
mkdir -p data
sqlite3 -bail data/sessions-v2.sqlite3 < sql/schema.sql
```

Set `DEEPSEEK_API_KEY` in your local environment and run these commands from `agent-core/`. Live requests send your prompt and selected history to the configured provider and may incur charges.

```sh
uv run --locked python -m agent_core.engine --session-id demo-01 "Remember that my project is called Orion."
uv run --locked python -m agent_core.engine --session-id demo-01 "What is my project called?"
```

Choose an unused ID for a fresh conversation. Omitting `--session-id` reuses a fixed demo session. The default SQLite store keeps messages and tool results in plain text at `agent-core/data/sessions-v2.sqlite3`. Keep the database and API keys out of version control.

### Where to read next

The walkthroughs linked below are in Chinese.

| Question | Source | Walkthrough |
| --- | --- | --- |
| When does the loop stop? | [Engine](agent-core/src/agent_core/engine.py) · [Messages and decisions](agent-core/src/agent_core/contracts.py) | [Tutorial](agent-core/docs/tutorial.md) · [Loop diagrams](agent-core/docs/agent-loop.md) |
| How does the model request a local function? | [DeepSeek adapter](agent-core/src/agent_core/models/deepseek.py) · [Tool registration](agent-core/src/agent_core/tools/bootstrap.py) | [Tool routing](agent-core/docs/deepseek-harness-tool-routing.md) |
| How does the next turn recover history? | [Session manager](agent-core/src/agent_core/session/manager.py) · [SQLite store](agent-core/src/agent_core/session/sqllite/store.py) | [Session lifecycle and incremental writes](agent-core/docs/python-session-manager.md) |
| Which messages fit in the next request? | [Context manager](agent-core/src/agent_core/context/manager.py) · [Sliding window](agent-core/src/agent_core/context/window.py) | [Token counting](agent-core/docs/token-meter.md) · [Context budgets](agent-core/docs/context-manager.md) |

The engine runs synchronously and handles one local tool call per model decision. The DeepSeek adapter is ready to use. OpenAI's `decide()`, history summaries, and long-term memory remain exercises. See the [package guide](agent-core/readme.md), [architecture notes](agent-core/docs/architecture.md), and [configuration](agent-core/config/application.toml).
