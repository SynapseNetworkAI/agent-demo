# 手写 Agent 核心引擎

[进阶阅读｜DeepSeek Harness 的工具路由与按需加载](docs/deepseek-harness-tool-routing.md)

[进阶阅读｜DeepSeek Harness 如何管理和压缩上下文](docs/deepseek-harness-context.md)

[快速复习｜Agent 每轮发送哪些消息？](docs/agent-loop.md)

目标是亲手写出一个能决定何时调用工具、读取工具结果并停止的 Python Agent。第一版只做单任务、同步、每轮一次决策，方便在断点里逐条检查消息。

## 统一配置与会话

项目的运行参数集中在 [config/application.toml](config/application.toml)。在 agent-core 目录运行，建议使用 Python 3.11+ 和 uv。

```sh
# 离线测试，不需要真实密钥
uv run python -m unittest discover -s tests -v

# 同一会话连续提问，真实请求将发送问题及相关历史，可能产生费用
uv run python -m agent_core.engine --session-id study "我的名字叫 Cliff"
uv run python -m agent_core.engine --session-id study "我叫什么？"

# 可显式指定另一份相同结构的配置
uv run python -m agent_core.engine --config config/application.toml "你好"
```

| 配置段 | 使用方式 |
| --- | --- |
| agent | max_steps 限制每个问题的模型决策次数。timeout 按秒计，进入和离开同步调用时检查，不能强制中断阻塞中的函数。max_parallel_tools 当前只支持 1 |
| model | provider 选择供应商。timeout 是单次 SDK 超时，max_retries 控制请求重试 |
| model.deepseek | [DeepSeekModel](src/agent_core/models/deepseek.py) 使用 model、base_url、max_tokens、temperature、thinking、web_search。混合使用联网搜索和本地工具时保持 thinking 开启 |
| model.openai | [OpenAIModel](src/agent_core/models/openai_adapter.py) 接收配置，decide 留作手写练习，调用会抛出 NotImplementedError |
| session | storage 可选 sqlite 或 memory。默认 SQLite 按会话 ID 在任务成功后保存。auto_save=false 允许读取历史但不保存本轮。memory 只保留单次运行的历史 |

- api_key_env 只填环境变量名，默认读取 DEEPSEEK_API_KEY。仅使用可信配置，base_url 决定密钥和消息会发送到哪里。已有环境变量可直接使用，本地 .env 可用 `uv run --env-file .env python -m agent_core.engine "你好"` 加载。
- 默认配置与数据库相对路径均按源码项目根目录定位，PyCharm 工作目录变化不会另建数据库。--config 的相对路径按启动目录解析。单独安装 wheel 时请显式提供外部配置及绝对数据库路径。
- 命令行省略 --session-id 时生成并显示新 ID。复用 ID 会把已有历史发送给当前模型，切换供应商时建议开新会话。SQLite 明文保存消息、工具结果和回传字段，请勿提交数据库。
- [启动入口](src/agent_core/engine.py) 调用 [load_settings](src/agent_core/config/loader.py) 一次，向[工厂](src/agent_core/models/factory.py)注入模型配置，向 run 传入轮数、超时和会话。直接调用 run 仍可传入 Mock 模型和内存会话。

## 会话增量保存

[SQLiteSessionStore](src/agent_core/session/sqllite/store.py) 按会话 ID 和消息序号追加。加载 1,000 条历史再完成一次普通问答，保存时只插入新增的 2 条。重复保存同一个快照不改写数据库。读取会话时仍会加载全部历史。

同一会话只支持追加。若另一进程已写入不同内容，保存会抛出 `SessionConflictError`。请重新加载并核对最新历史，避免自动重放有副作用的工具。保存失败会回滚本批写入，已提交的历史保持不变。

[架构设计](docs/architecture.md) · [手写教程](docs/tutorial.md) · [两轮调用测试](tests/test_agent_loop.py)
