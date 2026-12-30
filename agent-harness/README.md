# agent-harness · 公共 Python SDK

[架构与调用时序](docs/architecture.md) · [RAG 手写项目](../agent-rag/README.md) · [Workflow](../agent-workflow/README.md) · [自研引擎](../local-harness/README.md)

两个应用都需要按配置选择模型、识别调用结果、记录费用和排查故障。公共包承担这些共性职责，业务应用继续决定任务怎么重试、用户可以读取哪些文档，以及数据保存到哪里。

| 目录 | uv 发行名 | Python 导入名 | 用途 |
| --- | --- | --- | --- |
| `agent-harness/` | `agent-harness-sdk` | `agent_harness_sdk` | 公共接口、能力路由、日志、用量、估价 |
| `local-harness/` | `agent-harness` | `agent_harness` | 已有自研 Agent Loop 与会话 SDK，保留现有导入兼容性 |
| `agent-rag/` | `agent-rag` | `agent_rag` | 资料处理、检索、引用与评测 |
| `agent-workflow/` | `agent-workflow` | `agent_workflow` | 工作流、执行凭据、验收、交付与报表 |

## 入口怎么选

| 用途 | 应用入口 | 公共 SDK | 数据出口 |
| --- | --- | --- | --- |
| 开发、写测试、修复 | [create_executor](../agent-workflow/src/agent_workflow/bootstrap.py) | [AgentClient](src/agent_harness_sdk/contracts.py) 打开会话，`AgentSession.run` 执行单次业务输入 | 工作流调用凭据和 SQLite 账单 |
| 问题改写、检索规划、生成 | [build_runtime](../agent-rag/src/agent_rag/runtime.py) | [TextModel](src/agent_harness_sdk/providers/text.py) 只发送文本，无工具与持久会话 | RAG 的 `data/usage/` 实验记录 |

[注册表](src/agent_harness_sdk/registry.py)按配置名和能力选择工厂。两条路径共用 [Invocation](src/agent_harness_sdk/contracts.py)、[调用日志与计量异常处理](src/agent_harness_sdk/telemetry.py) 和[估价规则](src/agent_harness_sdk/metering/)。应用各自读取 TOML、注入存储。这个包无需建表，也没有独立服务进程。

## 选择依赖

基础包依赖 Python 3.11+ 和 HTTPX。按应用选择下面的安装命令，从仓库根目录运行。`--inexact` 保留共享环境里其他项目已安装的依赖。

```bash
uv sync --locked --package agent-rag --no-dev --inexact --python 3.12
uv sync --locked --package agent-workflow --extra deepseek --no-dev --inexact --python 3.12
uv sync --locked --package agent-workflow --extra local --no-dev --inexact --python 3.12
uv sync --locked --package agent-workflow --extra codex --no-dev --inexact --python 3.12
```

| 执行配置 | 实现 | 运行前准备 |
| --- | --- | --- |
| `rag_readonly` | [Chat Completions](src/agent_harness_sdk/providers/text.py) | [RAG 配置](../agent-rag/config/application.toml)指定服务、模型与密钥变量名，默认读 `DEEPSEEK_API_KEY` |
| `ds_v1` | [DeepSeek Harness](src/agent_harness_sdk/providers/deepseek.py) | Workflow 默认。使用随 SDK 安装的运行时，模型名必须出现在服务的模型列表 |
| `local_v1` | [自研引擎桥接](src/agent_harness_sdk/providers/local.py) | 按[自研项目](../local-harness/README.md)初始化独立会话库，适合学习工具循环 |
| `codex_v1` | [Codex](src/agent_harness_sdk/providers/codex.py) | 可选。为 `<data_root>/codex` 单独认证，按[配置示例](../agent-workflow/config/application.toml)选择账号可用的模型与沙箱 |

## 回归验证

```bash
uv sync --locked --all-packages --all-extras --python 3.12
./agent-harness/infra/test.sh
./agent-rag/infra/start.sh check
./agent-rag/infra/test.sh
./agent-workflow/infra/test.sh --all
./local-harness/infra/test.sh
```

Workflow 的官方 DeepSeek SDK 集成测试只访问本机回放服务。Codex 测试使用官方 Python 类型和签名约束的替身，未安装可选依赖时跳过。RAG 的 `generate` 是独立的真实模型联调命令，详见 [RAG 指南](../agent-rag/README.md)。
