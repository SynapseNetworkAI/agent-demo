# Agent Demo

[中文](#中文) · [English](#english) · [项目架构](#五个子项目如何协作) · [快速开始](#快速开始) · [学习路线](#学习路线)

## 中文

**Agent Demo 是一个用 Python 学习 AI Agent 开发的实践项目。** 你可以从零实现一个会调用工具、能记住对话的 Agent，再通过知识库问答和自动化开发两个应用，学习如何验证模型给出的答案和代码。

| 想解决的问题 | 可以动手做的实验 |
| --- | --- |
| 模型怎样使用本机工具？ | [回放一次磁盘查询](#一次提问为什么会请求模型两次)，观察模型提出请求、引擎执行工具、模型根据结果作答。 |
| 怎样让回答有据可查？ | [把问题里的“周六”换成“周日”](#检索到了相似文档就能回答吗)，观察检索结果和引用，了解何时应该拒答。 |
| 怎样让 Agent 交付可审查的代码？ | [跟踪一次开发任务](#怎样确认交付的代码通过了验收)，看开发、补测试、修复和独立验收如何衔接。 |

### 五个子项目如何协作

仓库包含四个 Python 包和一个 Web 前端。**知识库问答和自动化开发是两个独立应用**，都通过公共 SDK 调用模型。自研引擎可以单独运行，也可以作为 SDK 的一种会话实现。

```mermaid
flowchart TD
    Web["agent-workflow-web<br/>任务看板"] -->|HTTP| Flow["agent-workflow<br/>FastAPI 与 Worker"]
    Flow -->|领取任务、保存进度| DB[("SQLite 任务库")]
    Flow -->|独立验收与交付| Git["Git 工作区与 GitHub"]
    Flow -->|Agent 会话| SDK["agent-harness<br/>公共 Python SDK"]
    Rag["agent-rag<br/>知识库问答实验"] -->|无工具文本生成| SDK
    Rag -->|切分与编码| Data["本地文档与 BGE 向量"]
    SDK -->|local_v1| Local["local-harness<br/>自研 Agent Loop"]
    SDK -->|ds_v1 或 codex_v1| External["DeepSeek Harness 或 Codex"]
    SDK -->|rag_readonly| Text["Chat Completions"]
```

| 子项目 | 负责什么 | 从哪里读起 |
| --- | --- | --- |
| [local-harness](local-harness/README.md) | 自研引擎，处理模型决策、工具执行、会话持久化和上下文预算 | [核心循环](local-harness/src/agent_harness/engine.py) · [消息协议](local-harness/src/agent_harness/contracts.py) · [配置](local-harness/config/application.toml) |
| [agent-harness](agent-harness/README.md) | 公共 SDK，按能力选择适配器，统一调用日志、Token 用量和费用估算 | [接口](agent-harness/src/agent_harness_sdk/contracts.py) · [注册表](agent-harness/src/agent_harness_sdk/registry.py) · [调用时序](agent-harness/docs/architecture.md) |
| [agent-rag](agent-rag/README.md) | 从文档加载、切分和向量编码，逐步练习检索、引用、拒答与 Agentic RAG 评测 | [数据流](agent-rag/docs/architecture.md) · [文本模型入口](agent-rag/src/agent_rag/runtime.py) · [配置](agent-rag/config/application.toml) |
| [agent-workflow](agent-workflow/README.md) | 管理任务队列、Worker 租约、失败恢复、Git 工作区、验收和草稿 PR | [单步执行](agent-workflow/src/agent_workflow/workflow/scheduling/runner.py) · [任务表](agent-workflow/sql/schema.sql) · [配置](agent-workflow/config/application.toml) |
| [agent-workflow-web](agent-workflow-web/README.md) | React + TypeScript 任务看板，提交任务、查看执行消息和费用、手动重试 | [界面设计](agent-workflow-web/docs/ui-design.md) · [API 代理](agent-workflow-web/vite.config.ts) |

**两个 Harness 怎么选？** 想看模型如何决定调用工具，读 `local-harness`（导入名 `agent_harness`）。想让应用切换模型或 Agent SDK，读 `agent-harness`（导入名 `agent_harness_sdk`）。公共 SDK 随应用进程运行，无需单独部署。

[Workflow](agent-workflow/src/agent_workflow/bootstrap.py) 使用 `AgentClient` 打开会话。开发、编写测试和修复可以分别保留执行记录。[RAG](agent-rag/src/agent_rag/runtime.py) 使用 `TextModel` 做无工具文本生成，本地向量编码由 [BgeEmbedder](agent-rag/src/agent_rag/embeddings.py) 负责。两个应用共用[计价规则](agent-harness/src/agent_harness_sdk/metering/)，各自保存配置、业务数据和用量记录。

### 快速开始

在仓库根目录使用 Python 3.12、uv 和 Git。四个 Python 包共用根目录的 `.venv` 和 [uv.lock](uv.lock)。下面的命令安装全部 Python 依赖。只学一个项目时可[按需安装](agent-harness/README.md#选择依赖)。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
```

以下三个实验可以任选一个开始。首次安装依赖和下载 BGE 权重需要网络，实验本身无需 API 密钥、真实 GitHub 仓库或运行中的看板。

#### 一次提问为什么会请求模型两次

```sh
(cd local-harness && ../.venv/bin/python -m unittest tests.models.test_deepseek_loop.DeepSeekLoopTests.test_disk_round_trip -v)
```

在[磁盘查询回放](local-harness/tests/models/test_deepseek_loop.py)中，一次“磁盘还剩多少”的提问触发了两次模型请求。

1. 模型先返回 `Call`。引擎按名称找到 `get_disk_space`，将调用请求和工具结果用相同的 `call_id` 配对。
2. 引擎把问题、调用请求、工具结果一起交给模型。模型返回 `Answer`，本轮结束。

这四条消息共用一个 `turn_id`。继续追问时，`session_id` 不变，新的问题会获得新的 `turn_id`。可以在 [engine.run](local-harness/src/agent_harness/engine.py) 设置断点，观察两次请求的历史快照。

#### 检索到了相似文档就能回答吗

```sh
./agent-rag/infra/start.sh check
./agent-rag/infra/setup_bge.sh
.venv/bin/python agent-rag/docs/labs/qinghe_bank_rag.py --attention
```

`check` 校验 5 篇资料和 [20 道教学题](agent-rag/examples/questions.csv)的清单，其中 5 道应当拒答。它只检查数据，模型的答题效果要通过[逐单元评测](agent-rag/docs/evaluation-guide.md)另行验证。

[青禾银行实验](agent-rag/docs/qinghe-bank-rag.md)使用一组虚构的银行资料，默认在本地编码、检索并按规则摘录原文。问“青禾银行周六几点开门？”时，答案是“周六上午 9 点”，并标出来源。换成“周日”后，周六的资料仍然很相似，但缺少周日的营业信息，程序返回 `insufficient`。这就是检索后还要核对证据的原因。

**手写进度**　文档加载、固定窗口与章节切分、BGE 编码和余弦相似度已有实现。接下来从 [MemoryIndex.visible 和 DenseRetriever.search](agent-rag/docs/memory-index-dense-retriever.md) 开始，逐步完成通用索引、检索、证据组装、引用校验、评测与 Agent 决策。相关练习保留了接口和测试。

#### 怎样确认交付的代码通过了验收

```sh
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_automated_delivery.DeliveryTests.test_full_flow_verified_head_and_one_pr -v)
```

[交付回放](agent-workflow/tests/workflow/test_automated_delivery.py)使用临时 Git 仓库和 SQLite，用测试替身模拟模型与 GitHub。开发 Agent 改代码，测试 Agent 补用例，Worker 在独立工作区运行 `unittest`。测试失败后进入修复和复验。最后核对草稿 PR 的提交与通过验收的提交一致，任务才进入 `READY`。合并由维护者决定。

### 学习路线

| 学习方向 | 推荐阅读顺序 |
| --- | --- |
| 自己实现 Agent | [手写教程](local-harness/docs/tutorial.md) → [工具循环](local-harness/docs/agent-loop.md) → [会话保存](local-harness/docs/python-session-manager.md) → [上下文预算](local-harness/docs/context-manager.md) → [增量摘要](local-harness/docs/context-compressor.md) |
| 从基础 RAG 到 Agentic RAG | [八周计划](agent-rag/docs/learning-plan.md) → [加载文档](agent-rag/docs/document-loader.md) → [切分](agent-rag/docs/fixed-window.md) → [向量与相似度](agent-rag/docs/embedding-cosine.md) → [全量检索、IVF 与 HNSW](agent-rag/docs/vector-index.md) → [评测与回归](agent-rag/docs/evaluation-guide.md) |
| 接入另一种 Agent SDK | [选择接口](agent-harness/README.md#入口怎么选) → [适配器实现](agent-harness/src/agent_harness_sdk/providers/) → [调用记录与计量](agent-harness/src/agent_harness_sdk/telemetry.py) |
| 把 Agent 放进工作流 | [自动开发设计](agent-workflow/docs/automated-development.md) → [Worker 调试](agent-workflow/docs/workflow-worker.md) → [租约与接管](agent-workflow/docs/workflow-recovery.md) → [单任务费用](agent-workflow/docs/metering.md) → [看板操作](agent-workflow-web/README.md#从卡片跟踪任务) |

延伸阅读包括 [RAG、BERT 与 Transformer 中英文论文](agent-rag/README.md#论文与引用出处)、[ApeMind 实战课笔记](agent-rag/docs/apemind-course.md)和[检索器与工具预算中文研读版](agent-rag/docs/ApeMind-Retriever-vs-Tool-Budget-zh-CN.pdf)。后两份资料分别整理自 [ApeMind 课程](https://apemind.ai/docs/course/index.html)和[英文技术报告](https://apemind.ai/papers/apemind-retriever-vs-tool-budget.pdf)。

### 运行真实应用

按需选择下列入口。涉及真实模型的命令可能产生费用，请通过环境变量提供密钥。

<details>
<summary>自研引擎 · 用同一个会话连续提问</summary>

按[本地启动说明](local-harness/README.md#本地启动与测试)准备 `DEEPSEEK_API_KEY`。首次使用 SQLite 时初始化[会话表](local-harness/sql/schema.sql)，之后复用 `--session-id`。

```sh
.venv/bin/python local-harness/infra/init_db.py
./local-harness/infra/start.sh --session-id study "磁盘还剩多少？"
./local-harness/infra/start.sh --session-id study "换算成 MiB 是多少？"
```

</details>

<details>
<summary>知识库问答 · 从本地摘录切换到文本模型</summary>

先准备上面的 BGE 权重，再按 [RAG 模型配置](agent-rag/README.md#单独验证模型连接)设置密钥。下面的命令让[青禾银行示例](agent-rag/docs/labs/qinghe_bank_rag.py)在找到证据后调用文本模型。用量记录保存在 `agent-rag/data/usage/`。

```sh
.venv/bin/python agent-rag/docs/labs/qinghe_bank_rag.py "青禾银行周六几点开门？" --generate
```

</details>

<details>
<summary>自动化开发 · 分别启动 API、看板和 Worker</summary>

先核对[工作流配置](agent-workflow/config/application.toml)。API 和 Worker 应使用同一个[数据目录](agent-workflow/README.md#data-root)，默认 `~/.agent_workflow/data/`。只登记受信任且有权写入的 GitHub 仓库。

```sh
# 终端 A，首次使用时先建库，再启动 FastAPI
.venv/bin/python agent-workflow/infra/init_db.py
./agent-workflow/infra/start.sh api
```

```sh
# 终端 B，使用 Node.js 22 和 npm 启动看板
./agent-workflow-web/infra/start.sh
```

打开[本地看板](http://127.0.0.1:5173/)或 [API 文档](http://127.0.0.1:8000/docs)。当前 API 使用固定本地身份，请仅绑定回环地址。此时提交的任务在队列中等待，Worker 需独立启动。

在终端 C 按[执行与验收环境说明](agent-workflow/README.md#verification)准备 `DEEPSEEK_API_KEY`、Git 推送凭据、GitHub CLI 和系统沙箱或 Docker。默认 `ds_v1` 使用官方 DeepSeek Harness，`codex_v1` 可选。`local_v1` 适合学习工具循环，目前缺少自动开发所需的文件编辑工具。

```sh
# 只检查环境，不领取任务
./agent-workflow/infra/start.sh worker --check-db
./agent-workflow/infra/start.sh worker --profile ds_v1 --check
gh auth status --hostname github.com
```

**下面的命令会持续领取真实任务，可能向模型服务发送任务和源码、推送分支、创建草稿 PR。** 目标分支缺失时，Worker 优先从远端 `master` 创建，其次使用 `main`。只想运行一个步骤时，去掉 `--watch`。

```sh
./agent-workflow/infra/start.sh worker --profile ds_v1 --watch
```

遇到问题可按步骤查看[本轮消息](agent-workflow/docs/fastapi-workflow.md#turn-messages)、[安全重试条件](agent-workflow/docs/execution-journal.md#manual-retry)和[工作流测试索引](agent-workflow/tests/README.md)。

</details>

### 回归测试

```sh
./local-harness/infra/test.sh
./agent-harness/infra/test.sh
./agent-rag/infra/test.sh
./agent-workflow/infra/test.sh
(cd agent-workflow-web && npm test)
```

Workflow 测试需要允许在回环地址启动临时回放服务。前端需先安装 [npm 依赖](agent-workflow-web/README.md#启动)。手写练习按各项目教程单独运行，尚未实现的方法会抛出 `NotImplementedError`。

## English

**Agent Demo is a Python workspace for building agents, answering questions from documents, and automating software delivery.** You can explore each path independently. Four Python packages share one uv environment. The React task board has its own npm dependencies.

| Project | What you can explore |
| --- | --- |
| [Local Harness](local-harness/README.md#english) | Follow a model decision through a tool call, a saved conversation and the next request. Inspect sliding windows and incremental summaries. |
| [Agent Harness](agent-harness/README.md) | Use one Python SDK for agent sessions and tool-free text calls, with shared logging, usage tracking and cost estimates. |
| [Agent RAG](agent-rag/README.md) | Load and split documents, encode passages with BGE and check whether a passage supports an answer. The general retriever, evaluation pipeline and agent loop are hands-on exercises. |
| [Agent Workflow](agent-workflow/README.md#english) | Follow a task through development, test writing, independent verification and a draft PR. A maintainer decides whether to merge. |
| [Agent Workflow Web](agent-workflow-web/README.md#english) | Submit tasks, inspect tool messages and costs, and retry eligible failures from the board. |

The [architecture diagram](#五个子项目如何协作) shows the two applications sharing `agent_harness_sdk`. Workflow opens agent sessions, using DeepSeek Harness by default. RAG calls a text model and computes embeddings locally. Each application owns its data. The standalone engine is imported as `agent_harness`.

### Quick start

Run from the repository root with uv, Python 3.12 and Git. After dependency installation, these checks run without API keys or remote writes.

```sh
uv sync --locked --all-packages --all-extras --python 3.12
(cd local-harness && ../.venv/bin/python -m unittest tests.models.test_deepseek_loop.DeepSeekLoopTests.test_disk_round_trip -v)
./agent-rag/infra/start.sh check
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_automated_delivery.DeliveryTests.test_full_flow_verified_head_and_one_pr -v)
```

The [tool replay](local-harness/tests/models/test_deepseek_loop.py) shows how one question leads to two model requests. The RAG check validates the dataset of five documents and twenty questions. For an actual retrieval example, [prepare BGE and run the bank demo](#检索到了相似文档就能回答吗). The [delivery test](agent-workflow/tests/workflow/test_automated_delivery.py) uses a temporary repository and checks that the draft PR points to the verified commit.

See [live application setup](#运行真实应用) before starting a Worker. It can send source code to a provider, incur charges, push branches and create draft PRs.
