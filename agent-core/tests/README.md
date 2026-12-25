# 按类或函数查找测试

从 `src/agent_core/` 下的包名找同名测试包，再按类或函数找文件。例如 [SummaryStrategy](../src/agent_core/context/summary/strategy.py) 的用例在 [context/summary/test_summary_strategy.py](context/summary/test_summary_strategy.py)。同一个类的多个方法放在同一个测试文件里。

## 第 05 题怎么跑

先打开 [transition](../src/agent_core/workflow/state.py) 和 [WorkflowStateTests](workflow/test_workflow_state.py)，对照 `test_claim` 看任务被领取时如何从 `WorkflowState.PENDING` 进入 `WorkflowState.EXECUTING`。在 `agent-core/` 目录执行以下命令。

```sh
# 只跑一个方法
uv run --locked python -m unittest tests.workflow.test_workflow_state.WorkflowStateTests.test_claim -v

# 跑一个测试类
uv run --locked python -m unittest tests.workflow.test_workflow_state.WorkflowStateTests -v

# 跑一个包，包含它下面的所有测试文件
uv run --locked python -m unittest discover -s tests/workflow -t . -v

# 跑全部测试
uv run --locked python -m unittest discover -s tests -t . -v
```

`-s` 指定从哪里开始查找，`-t .` 指定从当前项目目录导入。要单独验证摘要功能，把 `-s tests/workflow` 换成 `-s tests/context/summary` 即可。

## 领取完成后，怎样单独测试 _process

[process_lab.py](workflow/process_lab.py) 按分派、提问、执行、验收拆成四组。[harness_lab.py](harness/harness_lab.py) 检查轮次、模型决策和会话保存。[executor_lab.py](workflow/executor_lab.py) 先用 SDK 替身检查适配器，再接入真实引擎。`*_lab.py` 需要显式运行，保留占位符时会报 `NotImplementedError`。具体命令见[分组自测顺序](../docs/workflow-process.md#tests)。

## 自研 Harness SDK 从哪里开始

[接口测试](harness/test_sdk.py) 和 [Worker 装配测试](workflow/test_workflow_worker.py) 随默认回归运行，无需填写密钥。手写方法按下表逐组调试。

| 顺序 | 方法 | 测试类 |
| --- | --- | --- |
| E1 | `AgentHarness._turn_id` | `tests.harness.harness_lab.TurnIdTests` |
| E2 | `AgentHarness.run` | `tests.harness.harness_lab.HarnessRunTests` |
| E3 | `EngineAgentExecutor.execute` | `tests.workflow.executor_lab.AdapterTests` |
| 串联 | 真实引擎、会话与候选核验 | `tests.workflow.executor_lab.EngineExecutorTests` 和 `ProcessEngineTests` |

```sh
.venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v
```

## 源码与测试对照

| 被测类或函数 | 测试文件 | 关注点 |
| --- | --- | --- |
| [transition / WorkflowState](../src/agent_core/workflow/state.py) | [workflow/test_workflow_state.py](workflow/test_workflow_state.py) | 领取、执行、验收和异常状态 |
| [worker.main / DefaultWorkflowRunner](../src/agent_core/workflow/worker.py) | [workflow/test_workflow_worker.py](workflow/test_workflow_worker.py) | 单次调试、空队列、竞争失败、测试数据按队列顺序领取、提交结果 |
| [SQLiteWorkerStore](../src/agent_core/workflow/sqlite_worker.py) | [workflow/test_workflow_lease.py](workflow/test_workflow_lease.py) | 候选查询、双连接竞争、过期接管和回滚 |
| [工作流表](../sql/schema.sql) | [workflow/test_workflow_schema.py](workflow/test_workflow_schema.py) | 任务与会话的数据库约束 |
| [FastAPI 路由和请求模型](../src/agent_core/api/main.py) | [api/test_task_api.py](api/test_task_api.py) | 接口参数和响应协议 |
| [LocalTaskBoard](../src/agent_core/api/board.py) | [api/test_task_board.py](api/test_task_board.py) | 创建、重复提交和查询 |
| [load_settings](../src/agent_core/config/loader.py) | [config/test_loader.py](config/test_loader.py) | 路径解析与无效配置 |
| [run](../src/agent_core/engine.py) | [engine/test_engine.py](engine/test_engine.py) | 决策循环、工具执行和消息顺序 |
| [run_from_config](../src/agent_core/engine.py) | [engine/test_run_from_config.py](engine/test_run_from_config.py) | 会话恢复、保存和执行限制 |
| [create_model](../src/agent_core/models/factory.py) | [models/test_model_factory.py](models/test_model_factory.py) | 模型选择与配置传递 |
| [DeepSeekModel](../src/agent_core/models/deepseek.py) | [models/test_deepseek_loop.py](models/test_deepseek_loop.py) | 离线回放两次请求和摘要请求 |
| [ContextManager](../src/agent_core/context/manager.py) | [context/test_context_strategy.py](context/test_context_strategy.py) | 选择策略和分配预算 |
| [boundaries](../src/agent_core/context/window.py) | [context/test_boundaries.py](context/test_boundaries.py) | 系统消息和当前轮的边界 |
| [ContextCompressor](../src/agent_core/context/summary/compressor.py) | [context/summary/test_context_compressor.py](context/summary/test_context_compressor.py) | 摘要请求与长度限制 |
| [SummaryStrategy](../src/agent_core/context/summary/strategy.py) | [context/summary/test_summary_strategy.py](context/summary/test_summary_strategy.py) | 增量摘要和检查点复用 |
| [create_token_meter](../src/agent_core/context/token_meter/factory.py) | [context/token_meter/test_token_meter_factory.py](context/token_meter/test_token_meter_factory.py) | 显式配置和默认配置 |
| [DeepSeekTokenMeter](../src/agent_core/context/token_meter/deepseek_meter.py) | [context/token_meter/test_deepseek_meter.py](context/token_meter/test_deepseek_meter.py) | 本地词表和中文分词 |
| [OpenAITokenMeter](../src/agent_core/context/token_meter/openai_meter.py) | [context/token_meter/test_openai_meter.py](context/token_meter/test_openai_meter.py) | 词表复用和未知模型 |
| [SessionManager](../src/agent_core/session/manager.py) | [session/test_session_manager.py](session/test_session_manager.py) | 打开、恢复和保存会话 |
| [SummaryStore](../src/agent_core/session/summary_store.py) | [session/test_summary_store.py](session/test_summary_store.py) | 摘要持久化和版本冲突 |
| [fingerprint](../src/agent_core/session/summary_store.py) | [session/test_fingerprint.py](session/test_fingerprint.py) | 历史消息指纹 |
| [open_database](../src/agent_core/session/sqllite/database.py) | [session/sqllite/test_database.py](session/sqllite/test_database.py) | 数据库初始化和表结构检查 |
| [SQLiteSessionStore](../src/agent_core/session/sqllite/store.py) | [session/sqllite/test_session_store.py](session/sqllite/test_session_store.py) | 会话读写与冲突 |
| [SQLiteSessionStore.save_turn](../src/agent_core/session/sqllite/store.py) | [session/sqllite/test_turn_store.py](session/sqllite/test_turn_store.py) | 整轮保存、重试和并发 |

## 添加测试

- 给 `workflow/worker.py` 增加测试时，在 `tests/workflow/test_workflow_worker.py` 中补用例，测试方法以 `test_` 开头。新增子包时保留 `__init__.py`，方便 `unittest` 递归发现。
- 需要临时配置可以继承 [ConfigTestCase](config_fixture.py)。需要 SQLite 时用 [prepare_database](sqlite_fixture.py) 初始化临时库。`sqllite` 沿用源码包的拼写。
- [离线模型响应](fixtures/deepseek_disk.json) 供回放测试使用。[浏览器测试服务](serve_task_api.py) 的启动入口仍是 `tests.serve_task_api`。
