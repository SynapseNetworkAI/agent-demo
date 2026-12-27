# 自研 Agent Harness

[仓库首页](../README.md) · [English](#english) · [工作流接入](../agent-workflow/README.md) · [后续练习](../agent-workflow/docs/next-steps.md)

从 [engine.run](src/agent_harness/engine.py) 开始，跟踪 `Model.decide` 返回的 `Call` 和 `Answer`。自研引擎可以独立运行。会话、消息、摘要和分词器均归本项目管理。

[Agent Workflow](../agent-workflow/README.md) 通过 `local_v1` 调用这套 SDK。默认的 `ds_v1` 使用官方 DeepSeek Harness。切换工作流执行器用 `harness.default_profile`，切换本引擎的模型供应商用 `model.provider`。自研引擎已注册 `get_disk_space`，目前没有自动开发所需的文件编辑工具。

| 学习主题 | 阅读和练习 |
| --- | --- |
| 引擎和工具 | [架构](docs/architecture.md) · [手写教程](docs/tutorial.md) · [每轮消息](docs/agent-loop.md) · [工具路由](docs/deepseek-harness-tool-routing.md) |
| 上下文 | [Token 计量](docs/token-meter.md) · [窗口](docs/context-manager.md#budget-flow) · [增量摘要](docs/context-compressor.md#summary-flow) · [DeepSeek Harness](docs/deepseek-harness-context.md) |
| 会话与 SDK | [会话生命周期](docs/python-session-manager.md) · [SDK 定义](src/agent_harness/harness/sdk.py) · [会话与引擎回归](tests/harness/harness_lab.py) |
| 选修 · 自研上下文评测 | [第 13 题主线在 Workflow](../agent-workflow/docs/metering.md) · [架构、流程图和练习顺序](docs/evaluation.md) · [接口定义](src/agent_harness/evaluation/) · [契约与手写测试](tests/evaluation/) |

## 本地启动与测试

下面的命令在 `agent-harness/` 运行。默认使用仓库的 uv 环境。独立 Python 环境可用 `AGENT_HARNESS_PYTHON` 指定解释器的绝对路径。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
../.venv/bin/python infra/init_db.py
./infra/start.sh
./infra/test.sh
./infra/test.sh --all
```

[建库脚本](infra/init_db.py) 复用 [Harness 配置](config/application.toml) 的 `session.database`，可重复执行。`memory` 模式可跳过建库。使用 `AGENT_HARNESS_CONFIG` 可为整个进程指定另一份配置，命令行 `--config` 优先。分词器位于 [config/tokenizers](config/tokenizers)。

[启动脚本](infra/start.sh) 不带参数时显示用法。以下请求通过真实模型发送问题和所选历史，可能产生费用。先在本机设置 `DEEPSEEK_API_KEY`。

```sh
./infra/start.sh --session-id study "我的名字叫 Cliff"
./infra/start.sh --session-id study "我叫什么？"
```

[测试脚本](infra/test.sh) 默认运行离线回归。默认回归包括 SDK 会话与结果测试，`--all` 扫描全部 `*_lab.py`。只想调试工具循环与窗口，可以单独运行以下命令。

```sh
../.venv/bin/python -m unittest discover -s tests -t . -k test_disk_round_trip -v
../.venv/bin/python -m agent_harness.context.window
```

## Python SDK

下例会请求配置中的真实模型。使用 SQLite 自动保存，先按启动说明建库。希望离线调试时运行 `../.venv/bin/python -m unittest tests.harness.harness_lab -v` 即可。

```python
from agent_harness import AgentHarness, FinishReason

with AgentHarness() as sdk:
    session = sdk.start_session()
    first = session.run("记住项目的代号是松树")
    if first.finish_reason is FinishReason.COMPLETED:
        saved_id = first.session_id
        print(first.turn_id, first.final_response, first.usage)

        # 在同一个 SDK 会话里只读第一轮，保留这轮消息在整段历史中的位置。
        for position, message in sdk.read_turn(saved_id, first.turn_id):
            print(position, message.role, message.tool_name, message.call_id)

        # 模拟重新打开同一个会话。新一轮会自动读取已保存的对话。
        followup = sdk.resume_session(saved_id).run("项目的代号是什么？")
        print(followup.finish_reason, followup.final_response)
```

[公开入口](src/agent_harness/harness/sdk.py) 负责创建和恢复会话。[会话句柄](src/agent_harness/harness/session.py) 在 `run` 时严格加载需要恢复的历史。历史缺失或只有空会话记录时抛出 `SessionNotFound`，不会静默创建同名空会话。内存或关闭自动保存时仅支持在同一新句柄上继续。每次 `sdk.run(prompt)` 都开启独立对话。

[执行结果](src/agent_harness/harness/result.py) 包含真实轮次号、结束原因、回答、决策次数、本地工具次数和毫秒耗时。DeepSeek 模型返回实际用量时按本轮聚合，缺失时 `usage=None`。空白回答会在保存前被拒绝。模型或存储异常会抛出 `HarnessError`。引擎预算耗尽会返回 `max_steps` 或 `timeout`，不会保存未完成的消息。`cancelled` 为预留枚举。工作流的会话映射见[接入设计](../agent-workflow/docs/workflow-harness.md)。

### 只读查询和恢复会话有什么区别

| 入口 | 发生的操作 |
| --- | --- |
| `sdk.start_session()` | 分配独立的 SDK 会话编号，首次成功后才持久化 |
| `sdk.resume_session(session_id).run(prompt)` | 加载原会话并执行新问题，成功后追加一个新轮次 |
| `sdk.read_turn(session_id, turn_id)` | 用 SQLite 只读连接按轮次查询，返回有序的 `(position, Message)` 元组序列。没有匹配行时返回空元组 |
| `Session.turn_messages(turn_id)` | 在引擎内部的 `Session` 上读取当前内存快照，适合跟踪尚未保存的轮次 |

`read_turn` 需要 `storage = "sqlite"` 和 `auto_save = true`，不会创建模型或发起新请求。它跳过系统消息和 SDK 回放字段，默认只保留工具名与 `call_id`。传入 `include_tool_text=True` 可读取参数和结果正文。正文可能含敏感信息，[看板读取器](../agent-workflow/src/agent_workflow/adapters/messages.py)在返回给前端前遮盖常见凭据并缩写用户主目录。可运行 [SDK 只读回归](tests/harness/test_sdk.py) 验证跨轮位置和数据隔离。

## 查看字段说明

在 DBeaver 刷新 `sessions.sqlite3` 连接，打开「视图 → column_descriptions → 数据」，或运行下方查询。[建表 SQL](sql/schema.sql) 在字段旁标注中文名称，上方注释解释用途。已有数据库可重新运行 `../.venv/bin/python infra/init_db.py` 刷新说明视图，保留原表和数据。

```sql
SELECT column_name, description
FROM column_descriptions
WHERE table_name = 'messages'
ORDER BY ordinal_position;
```

## 配置

| 配置段 | 使用方式 |
| --- | --- |
| agent | max_steps 限制每个问题的模型决策次数。timeout 按秒计，进入和离开同步调用时检查，不能强制中断阻塞中的函数。max_parallel_tools 当前只支持 1 |
| model | provider 选择供应商。timeout 是单次 SDK 超时，max_retries 控制请求重试 |
| model.deepseek | [DeepSeekModel](src/agent_harness/models/deepseek.py) 使用 model、base_url、max_tokens、temperature、thinking、web_search。混合使用联网搜索和本地工具时保持 thinking 开启 |
| model.openai | [OpenAIModel](src/agent_harness/models/openai_adapter.py) 接收配置，`decide()` 和 `generate_text()` 留作手写练习，调用会抛出 NotImplementedError |
| context | `strategy` 默认使用 `sliding_window`，也可改为 `summary` 使用[增量摘要](docs/context-compressor.md)。两个策略使用相同的 `ContextManager.build()` 入口 |
| session | storage 可选 sqlite 或 memory。默认 SQLite 按会话 ID 在任务成功后保存。CLI 的 auto_save=false 允许读取历史但不保存本轮。SDK 跨进程恢复与只读查询均要求自动保存 |

- api_key_env 只填环境变量名，默认读取 DEEPSEEK_API_KEY。仅使用可信配置，base_url 决定密钥和消息会发送到哪里。已有环境变量可直接使用，本地 .env 可用 `uv run --env-file .env python -m agent_harness.engine "你好"` 加载。
- 默认使用本项目的 `config/application.toml`。配置文件位于 `config/` 时，数据库与分词器的相对路径从其上一级目录解析，否则从本项目根目录解析。`--config` 的相对路径按启动目录解析。单独安装 wheel 时请显式提供外部配置及绝对数据库路径。
- 当前命令行省略 `--session-id` 时会复用固定的示例 ID。要开始新会话，请显式传入一个未使用过的 ID。复用 ID 会把选中的历史发送给当前模型，切换供应商时建议开新会话。SQLite 明文保存消息、工具结果和回传字段，请勿提交数据库。
- [启动入口](src/agent_harness/engine.py) 调用 [load_settings](src/agent_harness/config/loader.py) 一次，向[工厂](src/agent_harness/models/factory.py)注入模型配置，向 run 传入轮数、超时和会话。直接调用 run 仍可传入 Mock 模型和内存会话。

## 按配置选择 Token 计量器

[计量器工厂](src/agent_harness/context/token_meter/factory.py) 与模型共用 `model.provider`。运行下面的示例只做分词，无需 API 密钥。

```python
from agent_harness.context.token_meter import create_token_meter

meter = create_token_meter()  # 使用缓存的默认配置
print(type(meter).__name__, meter.text_tokens("磁盘还剩多少"))
```

- `deepseek` 按 `model.deepseek.tokenizer_path` 加载本地分词器。旧配置省略路径时仍可调用模型，跳过本地估算。
- `openai` 用 [tiktoken](https://github.com/openai/tiktoken) 按 `model.openai.model` 选择编码，首次计量可能需要联网下载词表。模型请求仍留作手写练习。
- 使用自定义配置时传入 `create_token_meter(settings.model)`。模型实例只创建一次计量器。DeepSeek 在每轮请求前用 `count_payload()` 分别估算已组装的消息和工具，收到响应后显示 `usage.prompt_tokens`。处理会话快照时可直接调用 `meter.count(session.snapshot())`。

## 查看一次请求的上下文

`model.provider` 决定采用哪个模型适配器，`context.strategy` 决定如何选取历史。两者通过 [Model 协议](src/agent_harness/contracts.py) 协作。[ContextManager](src/agent_harness/context/manager.py) 仅在摘要模式下创建 [ContextCompressor](src/agent_harness/context/summary/compressor.py)，复用 `model.meter` 和 `model.generate_text()` 计量并生成纯文本摘要。引擎每次都先调用 `build()`，再调用同一模型的 `decide()`。[SummaryStrategy.build()](src/agent_harness/context/summary/strategy.py) 会复用有效检查点，只将旧摘要和新增移出的完整问答交给摘要器。详见[配置和调用流程图](docs/context-manager.md#wire)。

默认的 [SlidingWindow](src/agent_harness/context/window.py) 使用计量器检查会话快照。达到阈值时，它从最近一轮开始，按 `turn_id` 选取连续的完整问答。工具请求和对应的结果会一起保留或移出。模型没有计量器时，窗口返回完整快照，摘要模式会报错。

[预算流程图](docs/context-manager.md#budget-flow)区分任务初始化和每轮决策。默认教学窗口为 10,000，`threshold_ratio = 0.8`，`retain_ratio = 0.2`。对话输出预留 1,024，因此触发阈值为 8,000，近期整轮原文保留目标为 2,000。独立摘要请求固定预留 `summary_cap = 192`，输入上限为 9,808。调整触发比例只影响对话阈值。

`ContextManager.open(model, settings)` 在任务开始时计量一次固定工具定义。引擎每次调用 `manager.build(session)`，再把结果交给 `model.decide()`。工具返回后重新计量可见消息。消息估值加上固定工具估值达到阈值，就按所选策略处理。调试时可比较 `history.message_count` 与 `len(request_history)`。

旧接口迁移时，移除 `run()` 和 `build()` 中的 `token_budget` 实参，删除旧的 `context.token_budget` 和 `context.summary_input_budget` 配置。直接构造示例见[引擎接入](docs/context-manager.md#wire)。

## 按完整问答增量保存

[SessionManager](src/agent_harness/session/manager.py) 负责新建、恢复和保存会话。每次 `run()` 生成一个新的 `turn_id`，本次提问、工具请求、结果和最终回答共用这个 ID。可以通过 [Session](src/agent_harness/session/session.py) 的 `turn_messages(turn_id)` 按顺序取回整轮消息。

```python
from unittest.mock import Mock

from agent_harness.contracts import Answer
from agent_harness.engine import run
from agent_harness.session import SessionManager

sessions = SessionManager()  # 读取缓存的默认配置，也可显式传入 settings.session
model = Mock()
model.decide.return_value = Answer("记住了。")  # 离线示例，无需 API 密钥
with sessions.open("study") as session:
    result = run("我的名字叫小林", model, {}, session=session)
    turn_id = result.turn_id
    assert turn_id is not None
    print(session.turn_messages(turn_id))  # 本次提问和回答
```

在 SQLite 模式下，`with` 正常结束且开启 `auto_save` 才会写回。异常退出时跳过保存并关闭连接。内存模式每次打开都创建独立会话。只需要临时会话时，可直接调用 `SessionManager.new()`。

默认数据库为 `data/sessions.sqlite3`。[sql/schema.sql](sql/schema.sql) 定义 `sessions`、`messages`、`context_summaries` 与相关索引。`SessionManager.has_saved_turn` 可在引擎侧检查持久化结果。Workflow 使用 SDK 回执确认执行，查询历史时通过 `AgentHarness.read_turn()` 读取本轮，工作流库不复制聊天正文。

脚本可以重复执行，保留已有数据。建库脚本默认读取配置中的 `session.database`。纯内存模式使用 `session.storage = "memory"`，无需初始化。参见[两次提问和八条消息的示例](docs/python-session-manager.md#turn-id)。

[跟着 SessionManager 学 Python](docs/python-session-manager.md) 用执行流程图和离线实验解释 `with`、`as`、`yield`、`@contextmanager` 和 `@staticmethod`，以及 `return run(...)` 如何触发会话保存。

[SQLiteSessionStore.save_turn()](src/agent_harness/session/sqllite/store.py) 将一次提问、成对的工具消息和最终回答放进同一事务。加载 1,000 条历史再完成一次普通问答，保存时只插入新增的 2 条。每轮只为用户提问建立唯一索引，按 `(session_id, turn_id)` 查重。读取会话时仍会加载全部历史。

同一轮原样重试不会产生新记录。若同 ID 的内容不同，或模型生成回答后发现历史已被其他请求推进，自动保存会抛出 `SessionConflictError`。模型中途失败时保留已提交历史，未完成的消息不会落库，已执行的外部操作也不会被撤销。重试保存应复用原轮次和消息，重新运行 `run()` 会生成新的 ID。

详见[按轮写入、并发冲突、失败恢复和本地性能对比](docs/python-session-manager.md#save-turn)。手工构造的会话快照仍可使用 `store.save(session)`，这个入口会核对历史前缀。

[架构设计](docs/architecture.md) · [手写教程](docs/tutorial.md) · [两轮调用测试](tests/models/test_deepseek_loop.py)

---

## English

This package contains a synchronous Python agent loop. Follow [the repository walkthrough](../README.md#english) to replay a tool call, or browse the [test index](../agent-workflow/tests/README.md). Run the following commands from `agent-harness/` with Python 3.11+ and uv.

```sh
uv sync --locked --all-packages --all-extras --python 3.12
./infra/test.sh
../.venv/bin/python -m agent_harness.context.window
```

### Configuration and live requests

[application.toml](config/application.toml) controls four areas.

| Section | What it controls |
| --- | --- |
| `agent` | The maximum number of model decisions per question and the overall timeout. The engine runs one tool at a time and checks the deadline between synchronous calls. |
| `model` | The provider, per-request timeout, and retries. DeepSeek supports local tools and optional server-side web search. The OpenAI adapter's `decide()` and `generate_text()` are exercises. |
| `context` | `strategy` defaults to `sliding_window`. Select `summary` for [incremental summaries](docs/context-compressor.md). Both strategies use the same `ContextManager.build()` entry point. |
| `session` | SQLite or in-memory storage. With SQLite, `auto_save = false` lets you read existing history without writing new turns. |

Before the first SQLite run, initialize the database offline from `agent-harness/`. The [schema](sql/schema.sql) creates all three tables and the unique index. Running it again preserves existing rows. Use the path configured in `session.database` if you changed the default. In-memory sessions skip this step.

```sh
../.venv/bin/python infra/init_db.py
```

Set `DEEPSEEK_API_KEY` locally for live requests. Keep the key out of the configuration file. Check `base_url` before running a custom configuration. The provider receives your prompt and selected history, and may charge for the request.

```sh
../.venv/bin/python -m agent_harness.engine --config config/application.toml --session-id study-en "Remember my name is Lin."
../.venv/bin/python -m agent_harness.engine --session-id study-en "What is my name?"
```

Use a fresh ID to start a new conversation. The CLI reuses a fixed demo ID when you omit `--session-id`. Relative database and tokenizer paths resolve from the Harness project directory. A relative `--config` path resolves from your working directory.

### Inspect the next request

[Budget and strategy diagram](docs/context-manager.md#budget-flow) · [Incremental summary diagram](docs/context-compressor.md#summary-flow)

The [token meter factory](src/agent_harness/context/token_meter/factory.py) follows `model.provider`. DeepSeek uses the local tokenizer at `model.deepseek.tokenizer_path`. Omitting the path disables local counting and automatic windowing. The OpenAI meter uses `tiktoken` and may download its encoding on first use.

Both adapters follow the [Model protocol](src/agent_harness/contracts.py). In summary mode, [ContextManager](src/agent_harness/context/manager.py) creates a shared [ContextCompressor](src/agent_harness/context/summary/compressor.py) that reuses the model's meter and calls `model.generate_text()` with tools disabled. [SummaryStrategy.build()](src/agent_harness/context/summary/strategy.py) reuses a valid checkpoint and summarizes only the previous summary and newly displaced turns. On each step, [the engine](src/agent_harness/engine.py) calls `build()` and passes the selected history to `model.decide()`.

At task startup, `ContextManager.open(model, settings)` measures fixed tool definitions once. Each `manager.build(session)` uses the current messages. With the default DeepSeek teaching window of 10,000 tokens, the input threshold is 8,000 and the recent-history target is 2,000. Tool definitions count toward the threshold. A separate summary request has a fixed output cap of 192 tokens and an input limit of 9,808. Changing the trigger ratio leaves that cap unchanged.

### Read a saved SDK turn

The `local_v1` workflow adapter uses this package. The default `ds_v1` workflow uses the official DeepSeek Harness. With SQLite and automatic saving enabled, `AgentHarness.read_turn(session_id, turn_id)` returns ordered pairs of the original position and a message without running the model. It omits system messages and raw replay data. Pass `include_tool_text=True` to read tool arguments and output. Redact sensitive values before display. Use `resume_session(session_id).run(prompt)` to continue the conversation.

### Persist a conversation

[SessionManager](src/agent_harness/session/manager.py) restores a session on entry and saves completed turns on a successful exit when automatic saving is enabled. In-memory sessions last for one opening. [SQLite](src/agent_harness/session/sqllite/store.py) stores messages and tool results in plain text at `data/sessions.sqlite3`. Keep this file private.

Each `run()` creates a new `turn_id`. The store appends that turn in one transaction. Saving the same turn again with identical messages is safe. Conflicting content or a concurrent update raises `SessionConflictError`. If the loop fails, earlier committed turns remain available. External tool actions may already have taken effect.
