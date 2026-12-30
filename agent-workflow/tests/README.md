# 按类或函数查找测试

[仓库首页](../../README.md) · [Worker 运行说明](../README.md) · [自研引擎](../../local-harness/README.md) · [浏览器测试](../../agent-workflow-web/README.md#开发测试)

## 先验证从任务提交到草稿 PR

在 `agent-workflow/` 下使用仓库根目录的解释器。下面的测试使用临时 Git 仓库和数据库，官方 SDK 联调通过本机回放服务运行。无需付费密钥，不会向真实 GitHub 仓库推送。

```sh
../.venv/bin/python -m unittest tests.workflow.test_automated_delivery -v
../.venv/bin/python -m unittest tests.api.test_manual_retry tests.api.test_legacy_retry -v
../.venv/bin/python -m unittest tests.api.test_turn_messages tests.workflow.runtime_lab -v
```

| 功能 | 测试 | 关注点 |
| --- | --- | --- |
| [自动交付](../docs/automated-development.md) | [workflow/test_automated_delivery.py](workflow/test_automated_delivery.py) | 分支创建、隔离开发、补测试、验收失败后修复、核对原 PR |
| [手动重试](../docs/execution-journal.md#manual-retry) | [api/test_manual_retry.py](api/test_manual_retry.py) · [api/test_legacy_retry.py](api/test_legacy_retry.py) | Git 准备失败、模型明确拒绝、并发点击、旧归档取证 |
| [本轮消息](../docs/fastapi-workflow.md#turn-messages) | [api/test_turn_messages.py](api/test_turn_messages.py) · [SDK 只读测试](../../local-harness/tests/harness/test_sdk.py) | 任务与轮次归属、接管旧回执、按位置读取、工具参数与长输出、并行配对、凭据脱敏、损坏或缺失的归档 |
| [调度结果与异常](../docs/workflow-worker.md#outcomes) | [workflow/test_worker_outcomes.py](workflow/test_worker_outcomes.py) | 临时库子进程退出码、快照异常与失租、处理和清理同时失败、常驻轮询退避 |
| [Worker 数据库预检](../docs/workflow-worker.md#database-check) | [workflow/test_database_check.py](workflow/test_database_check.py) | 缺库、缺列、缺索引、无效文件、外键异常、写锁冲突、独立检查与正常启动 |
| [执行器生命周期与检查](../docs/workflow-harness.md#health) | [workflow/test_health.py](workflow/test_health.py)、[test_config.py](test_config.py) | 初始化与释放、手动探测、认证失败、缓存到期、检查失败不领取、配置校验 |
| [公共 SDK 依赖边界](../../agent-harness/docs/architecture.md) | [workflow/test_sdk_boundary.py](workflow/test_sdk_boundary.py) | 检查生产代码的导入方向、供应商目录隔离、Codex 认证与模型预检 |
| [权限和会话恢复](../../agent-harness/src/agent_harness_sdk/providers/deepseek.py) | [workflow/test_harness.py](workflow/test_harness.py)、[workflow/runtime_lab.py](workflow/runtime_lab.py) | 创建及恢复权限、发送前复核、单次业务输入、真实 SDK 本地回放 |

DeepSeek 归档测试需要本机 `zstd`，缺少命令时部分归档用例会跳过。

## 第 13 题怎样测试单任务成本

[学习路线和测试顺序](../docs/metering.md) · [数据对象](metering/test_contracts.py) · [离线约束](metering/test_schema.py)

在 `agent-workflow/` 执行以下命令可以分组复查。默认 `infra/test.sh` 已包含这些测试，包括原先的计量练习模块。测试只使用离线事件、虚构费率和临时 SQLite。

```sh
../.venv/bin/python -B -m unittest tests.metering.test_contracts tests.metering.test_schema -v
../.venv/bin/python -B -m unittest tests.metering.usage_lab -v
../.venv/bin/python -B -m unittest tests.metering.pricing_lab -v
../.venv/bin/python -B -m unittest tests.metering.recorder_lab -v
../.venv/bin/python -B -m unittest tests.metering.report_lab -v
../.venv/bin/python -B -m unittest tests.metering.pipeline_lab -v
```

## 第 06 题怎样测试执行日志

在 `agent-workflow/` 下先运行默认回归中的[执行日志约束](workflow/test_execution_journal.py)，再按[手写顺序](../docs/execution-journal.md)运行 [journal_lab](workflow/journal_lab.py)。后者可单独运行，也包含在 `--all` 中。默认回归包含[接管和失败分流](workflow/test_worker_recovery.py)及[跨 Worker 补交旧回执](workflow/test_harness.py)。测试只使用临时数据库，不调用模型。

```sh
../.venv/bin/python -m unittest tests.workflow.test_execution_journal tests.test_init_db -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab -v
```

分别在 `agent-harness` 和 `agent-workflow` 中按包名找测试，再按类或函数找文件。例如 [SummaryStrategy](../../local-harness/src/agent_harness/context/summary/strategy.py) 的用例在 [context/summary/test_summary_strategy.py](../../local-harness/tests/context/summary/test_summary_strategy.py)。同一个类的多个方法放在同一个测试文件里。

## 两个项目分别运行测试

在仓库根目录执行下列命令。默认运行离线回归，工作流另含本机 SDK 联调。加 `--all` 还会执行全部 `*_lab.py`，失败时返回非零退出码。

```sh
./local-harness/infra/test.sh
./agent-workflow/infra/test.sh
./local-harness/infra/test.sh --all
./agent-workflow/infra/test.sh --all
```

任务库用 [工作流夹具](sqlite_fixture.py) 建立，自研 SDK 联调使用 [独立会话夹具](config_fixture.py)。各自按对应项目 SQL 初始化临时文件。

## 官方 SDK 联调

[接入测试](workflow/test_harness.py) 使用临时 SQLite 和可控的 SDK 返回对象，随默认套件运行。[运行时联调](workflow/runtime_lab.py) 显式启动官方进程与本机模型回放服务。完整命令和后续手写顺序见[下一步](../docs/next-steps.md)。

## 第 05 题怎么跑

先打开 [transition](../src/agent_workflow/workflow/domain/state.py) 和 [WorkflowStateTests](workflow/test_workflow_state.py)，对照 `test_claim` 看任务被领取时如何从 `WorkflowState.PENDING` 进入 `WorkflowState.EXECUTING`。在 `agent-workflow/` 目录执行以下命令。

```sh
# 只跑一个方法
../.venv/bin/python -m unittest tests.workflow.test_workflow_state.WorkflowStateTests.test_claim -v

# 跑一个测试类
../.venv/bin/python -m unittest tests.workflow.test_workflow_state.WorkflowStateTests -v

# 跑一个包，包含它下面的所有测试文件
../.venv/bin/python -m unittest discover -s tests/workflow -t . -v

# 发现当前项目所有 test_*.py，用 --all 脚本另含 *_lab.py
../.venv/bin/python -m unittest discover -s tests -t . -v
```

`-s` 指定从哪里开始查找，`-t .` 指定从当前项目目录导入。要单独验证摘要功能，先进入 `agent-harness`，把 `-s tests/workflow` 换成 `-s tests/context/summary` 即可。

## 领取完成后，怎样单独测试 _process

[process_lab.py](workflow/process_lab.py) 按分派、提问、执行、验收拆成四组。[harness_lab.py](../../local-harness/tests/harness/harness_lab.py) 检查轮次、模型决策和会话保存。[executor_lab.py](workflow/executor_lab.py) 先用 SDK 替身检查适配器，再接入真实引擎。默认脚本包含 SDK 与执行器回归。单独运行 `../.venv/bin/python -m unittest tests.workflow.process_lab.VerifyTests -v` 可检查独立验收与报告匹配。具体命令见[分组自测顺序](../docs/workflow-process.md#tests)。

## 第 06 题怎样测试续租

在 `agent-workflow/` 目录运行以下命令。[12 个续租用例](workflow/renew_lab.py)使用临时 SQLite、固定毫秒时间和独立连接，不启动模型。默认回归不包含此练习，`--all` 会发现它。可按[调试路线](../docs/workflow-recovery.md#renew)逐个检查。

```sh
../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests.test_renew_extends_only_the_deadline -v
../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests -v
```

## 第 06 题怎样测试心跳

按[心跳练习](../docs/workflow-recovery.md#heartbeat-tests)先运行 11 个线程用例，再运行 6 个调度用例。`TickSignal` 只替换 `worker.Event` 来控制等待节拍，测试不用真实密钥。调度用例会核对 `run_once` 清理线程、取回最新票据和提交结果的顺序。

```sh
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests -v
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.RunnerHeartbeatTests -v
```

## 自研 Harness SDK 从哪里开始

[接口测试](../../local-harness/tests/harness/test_sdk.py) 和 [Worker 装配测试](workflow/test_workflow_worker.py) 随默认回归运行，无需填写密钥。手写方法按下表逐组调试。

| 顺序 | 方法 | 测试类 |
| --- | --- | --- |
| E1 | `validate_turn` | `tests.harness.harness_lab.TurnIdTests` |
| E2 | `HarnessSession.run` | `tests.harness.harness_lab.HarnessRunTests` |
| E3 | `HarnessExecutor.execute` | `tests.workflow.executor_lab.AdapterTests` |
| 串联 | 真实引擎、会话与候选核验 | `tests.workflow.executor_lab.EngineExecutorTests` 和 `ProcessEngineTests` |

```sh
../.venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v
```

## 源码与测试对照

| 被测类或函数 | 测试文件 | 关注点 |
| --- | --- | --- |
| [工作流连接](../src/agent_workflow/database.py) / [离线建库](../infra/init_db.py) | [test_database.py](test_database.py) · [test_init_db.py](test_init_db.py) | 离线建表，运行时只打开已有文件并启用外键，Worker 领取前做只读结构预检 |
| [transition / WorkflowState](../src/agent_workflow/workflow/domain/state.py) | [workflow/test_workflow_state.py](workflow/test_workflow_state.py) | 领取、执行、验收和异常状态 |
| [worker.main](../src/agent_workflow/workflow/worker.py) / [DefaultWorkflowRunner](../src/agent_workflow/workflow/scheduling/runner.py) | [workflow/test_workflow_worker.py](workflow/test_workflow_worker.py) | 单次调试、空队列、竞争失败、测试数据按队列顺序领取、提交结果 |
| [SQLiteWorkerStore](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | [workflow/test_workflow_lease.py](workflow/test_workflow_lease.py) | 候选查询、双连接竞争、过期接管和回滚 |
| [SQLiteWorkerStore.renew](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | [workflow/renew_lab.py](workflow/renew_lab.py) | 续租边界、最新票据、并发续租与接管、失败回滚 |
| [LeaseHeartbeat](../src/agent_workflow/workflow/scheduling/heartbeat.py) / [run_once](../src/agent_workflow/workflow/scheduling/runner.py) | [workflow/heartbeat_lab.py](workflow/heartbeat_lab.py) | 独立续租、停止与写入并发、失租后跳过提交、异常清理 |
| [SQLiteWorkerStore.finish](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | [workflow/test_workflow_finish.py](workflow/test_workflow_finish.py) | 执行凭据、候选登记、验收入队、重复提交与整批回滚 |
| [工作流表](../sql/schema.sql) | [workflow/test_workflow_schema.py](workflow/test_workflow_schema.py) | 任务、逻辑会话编号和步骤的数据库约束 |
| [FastAPI 路由和请求模型](../src/agent_workflow/api/main.py) | [api/test_task_api.py](api/test_task_api.py) | 接口参数和响应协议 |
| [LocalTaskBoard](../src/agent_workflow/api/board.py) | [api/test_task_board.py](api/test_task_board.py) | 创建、重复提交和查询 |
| [load_settings](../../local-harness/src/agent_harness/config/loader.py) | [config/test_loader.py](../../local-harness/tests/config/test_loader.py) | 路径解析与无效配置 |
| [run](../../local-harness/src/agent_harness/engine.py) | [engine/test_engine.py](../../local-harness/tests/engine/test_engine.py) | 决策循环、工具执行和消息顺序 |
| [run_from_config](../../local-harness/src/agent_harness/engine.py) | [engine/test_run_from_config.py](../../local-harness/tests/engine/test_run_from_config.py) | 会话恢复、保存和执行限制 |
| [create_model](../../local-harness/src/agent_harness/models/factory.py) | [models/test_model_factory.py](../../local-harness/tests/models/test_model_factory.py) | 模型选择与配置传递 |
| [DeepSeekModel](../../local-harness/src/agent_harness/models/deepseek.py) | [models/test_deepseek_loop.py](../../local-harness/tests/models/test_deepseek_loop.py) | 离线回放两次请求和摘要请求 |
| [ContextManager](../../local-harness/src/agent_harness/context/manager.py) | [context/test_context_strategy.py](../../local-harness/tests/context/test_context_strategy.py) | 选择策略和分配预算 |
| [boundaries](../../local-harness/src/agent_harness/context/window.py) | [context/test_boundaries.py](../../local-harness/tests/context/test_boundaries.py) | 系统消息和当前轮的边界 |
| [ContextCompressor](../../local-harness/src/agent_harness/context/summary/compressor.py) | [context/summary/test_context_compressor.py](../../local-harness/tests/context/summary/test_context_compressor.py) | 摘要请求与长度限制 |
| [SummaryStrategy](../../local-harness/src/agent_harness/context/summary/strategy.py) | [context/summary/test_summary_strategy.py](../../local-harness/tests/context/summary/test_summary_strategy.py) | 增量摘要和检查点复用 |
| [create_token_meter](../../local-harness/src/agent_harness/context/token_meter/factory.py) | [context/token_meter/test_token_meter_factory.py](../../local-harness/tests/context/token_meter/test_token_meter_factory.py) | 显式配置和默认配置 |
| [DeepSeekTokenMeter](../../local-harness/src/agent_harness/context/token_meter/deepseek_meter.py) | [context/token_meter/test_deepseek_meter.py](../../local-harness/tests/context/token_meter/test_deepseek_meter.py) | 本地词表和中文分词 |
| [OpenAITokenMeter](../../local-harness/src/agent_harness/context/token_meter/openai_meter.py) | [context/token_meter/test_openai_meter.py](../../local-harness/tests/context/token_meter/test_openai_meter.py) | 词表复用和未知模型 |
| [SessionManager](../../local-harness/src/agent_harness/session/manager.py) | [session/test_session_manager.py](../../local-harness/tests/session/test_session_manager.py) | 打开、恢复和保存会话 |
| [SummaryStore](../../local-harness/src/agent_harness/session/summary_store.py) | [session/test_summary_store.py](../../local-harness/tests/session/test_summary_store.py) | 摘要持久化和版本冲突 |
| [fingerprint](../../local-harness/src/agent_harness/session/summary_store.py) | [session/test_fingerprint.py](../../local-harness/tests/session/test_fingerprint.py) | 历史消息指纹 |
| [open_database](../../local-harness/src/agent_harness/session/sqllite/database.py) | [session/sqllite/test_database.py](../../local-harness/tests/session/sqllite/test_database.py) | 数据库初始化和表结构检查 |
| [SQLiteSessionStore](../../local-harness/src/agent_harness/session/sqllite/store.py) | [session/sqllite/test_session_store.py](../../local-harness/tests/session/sqllite/test_session_store.py) | 会话读写与冲突 |
| [SQLiteSessionStore.save_turn](../../local-harness/src/agent_harness/session/sqllite/store.py) | [session/sqllite/test_turn_store.py](../../local-harness/tests/session/sqllite/test_turn_store.py) | 整轮保存、重试和并发 |

## 添加测试

- 给 `workflow/worker.py` 增加测试时，在 `tests/workflow/test_workflow_worker.py` 中补用例，测试方法以 `test_` 开头。新增子包时保留 `__init__.py`，方便 `unittest` 递归发现。
- 需要临时配置可以继承 [ConfigTestCase](../../local-harness/tests/config_fixture.py)。在自研项目用 [Harness 夹具](../../local-harness/tests/sqlite_fixture.py) 初始化会话库，在工作流项目用 [Workflow 夹具](sqlite_fixture.py) 初始化任务库。`sqllite` 沿用源码包的拼写。
- [离线模型响应](../../local-harness/tests/fixtures/deepseek_disk.json) 供回放测试使用。[浏览器测试服务](serve_task_api.py) 的启动入口仍是 `tests.serve_task_api`。
