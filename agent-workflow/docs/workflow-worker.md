# Worker 如何领取任务并调用 engine.run

> 完整自动流程见[从开发到草稿 PR](automated-development.md)。下文的单步与只读示例用于调试。当前 `ds_v1` 使用隔离副本，跨开发、写测试和修复步骤传递提交，不共享 SDK 对话。

[项目首页](../README.md) · [调度结果与异常](#outcomes) · [跟着一张卡读源码](workflow-walkthrough.md) · [前端提交与表结构](fastapi-workflow.md) · [第 05 题状态图](python-agent/02-workflow.md#task05) · [第 06 题领取实战](workflow-claim.md) · [第 14 题](python-agent/04-evaluation.md#task14)

配置和数据位置见[统一数据目录](../README.md#data-root)。`worker.py` 管启动和装配，[scheduling/runner.py](../src/agent_workflow/workflow/scheduling/runner.py) 管单次领取到提交的完整过程。

**从看板提交，Worker 单独执行。** [worker.py](../src/agent_workflow/workflow/worker.py) 每次从 [application.toml](../config/application.toml) 指定的队列领取一步。默认 `ds_v1` 调用官方 DeepSeek Harness，可能产生模型费用。离线调试见 [SDK 与 Worker 测试](next-steps.md)。

<a id="debug"></a>

## 0. 在 PyCharm 跟踪任务的首次领取

1. 按[启动指南](../README.md)开启 FastAPI 和前端看板。点击「新建任务」，填写标题和验收条件，提交后检查卡片为 `PENDING`。
2. 在 PyCharm 选择仓库根目录的 `.venv/bin/python`，工作目录设为 `agent-workflow`。直接运行 `worker.py` 时，参数留空会持续轮询。要跟踪一次领取，选择模块 `agent_workflow.workflow.worker` 并留空参数，或在脚本参数中填写 `--profile ds_v1`。执行 DeepSeek 任务时需要 `DEEPSEEK_API_KEY`。
3. 单步模式在 [worker.py](../src/agent_workflow/workflow/worker.py) 的 `runner.run_once("worker-01")` 打断点。持续轮询时在 [polling.py](../src/agent_workflow/workflow/scheduling/polling.py) 的 `self.runner.run_once(self.worker_id)` 打断点。
4. 步入 [scheduling/runner.py](../src/agent_workflow/workflow/scheduling/runner.py) 的 `run_once`，展开 `work.ticket.run_id`，核对实际领取的任务。假设任务 17 和 18 都符合条件且 17 先入队，第一次调度只处理 17，18 留给下一次调度。

| PyCharm 运行参数 | 领取范围 |
| --- | --- |
| 脚本模式留空 | 按 `harness.default_profile` 持续轮询，空队列时等待 |
| 模块模式留空 | 单次调度，没有可领的步骤时直接退出 |
| `--watch` | 显式持续轮询，按 Ctrl+C 停止 |
| `--check-db` | 仅检查工作流数据库，打印实际文件路径，不初始化执行器、不请求模型或领取任务 |
| `--profile ds_v1 --check` | [只检查执行器和模型列表](workflow-harness.md#health)，不访问任务队列，不创建会话 |
| `--profile local_v1` | 只处理创建时已绑定自研 SDK 的任务。调试新卡先将默认配置改成 `local_v1` 并重启 API，再在前端提交 |
| `--database 路径` | 只覆盖 Worker 的数据库路径。调试看板任务时必须与 API 的实际数据库一致 |

<a id="database-check"></a>

### 启动时先检查任务库

在 [worker.py](../src/agent_workflow/workflow/worker.py) 的 `check_worker_database(settings.database)` 打断点。普通启动解析完 `--database` 和配置后先检查数据库。预检失败会在创建执行器之前退出，既不会消耗一次尝试，也不会把故障报告成空队列。`--check-db` 可以单独复查，退出码为 `0` 表示检查通过，`1` 表示失败。

1. [预检函数](../src/agent_workflow/workflow/persistence/database_check.py) 复用 `open_database`，只打开已存在的文件。检查 9 张表的必需字段、时间列类型、执行日志主键、模型明细与执行尝试的复合外键和用量归属索引，以及两个关键部分唯一索引。
2. 在读事务中执行 `PRAGMA quick_check(1)` 和 `PRAGMA foreign_key_check`。释放读快照后再用 `BEGIN IMMEDIATE` 申请写事务并立即回滚，不修改数据。若其他连接长时间持有写锁，先检查未完成的事务。
3. 检查只在启动时进行。预检成功不保留写锁，`claim` 和 `finish` 仍须各自核验执行权。普通连接、续租和每次轮询不重复扫描数据库。

例如旧库文件本身没有损坏，仍可能因为缺少 `workflow_steps.next_retry_at`，让 `next_step` 在查询前就报 `SQLITE_ERROR`。现在日志会列出缺失的表或字段。先确认实际数据库路径，再按[离线建库说明](../README.md)处理，Worker 不会在启动时删表或建表。可用[启动测试](../tests/workflow/test_database_check.py)在临时库中复现。

数据库检查通过后，在 `executor.initialize()` 看本机运行时与目录，再在 `self.health.ensure_ready(self.executor)` 观察领取前的模型检查。空队列会跳过这个断点。若出现 `ExecutorUnavailableError`，当前步骤还没有被这个 Worker 领取。检查密钥和服务地址后可用 `--check` 单独验证。

日志中出现「开始调用 Agent」表示已走到执行器，「Agent 返回」表示已得到轮次。查看 `workflow_agent_turns.status` 和看板事件可核对后续结果。只读运行即使取得完整回答，缺少可核验的 Git 候选时也会进入 `BLOCKED`。

### 六个断点

| 断点 | 方法与语句 | 步过后观察什么 |
| --- | --- | --- |
| 1 | [main](../src/agent_workflow/workflow/worker.py) 的 `runner.run_once("worker-01")` | 检查 `profile.name` 和 `settings.database`。任务应已由看板提交，Worker 只传自己的标识 |
| 2 | `run_once` 的 `work = self._claim_one(worker)` | 步入领取流程。拿到有效的 `work` 后，程序继续进入 `_process` |
| 3 | [next_step](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 的 `_find_candidate` | 在整条队列里过滤，再按 `created_at、run_id、step_id` 排序。首次领取前为 `PENDING`，`owner=None`，`epoch=0` |
| 4 | `claim` 的 `with self._transaction(write=True)` | 取得写锁后按复合主键重新查，防止另一个 Worker 已经领取。没有资格就返回 `None` |
| 5 | `next_state = state.transition(...)` | 步入 [state.py](../src/agent_workflow/workflow/domain/state.py)。`PENDING + CLAIMED` 算出 `EXECUTING`，还要由 `claim` 写入步骤、任务和事件并提交 |
| 6 | `_claim_one` 的 `snapshot = self.store.get(...)` | 比较旧 `step` 和最新 `current`。新步骤为 `RUNNING`，持有人为 `worker-01`，代次为 1，任务版本为 2。核验通过后返回 `ClaimedStep` |

```mermaid
flowchart TD
    A["前端提交任务"] --> C["FastAPI · POST /api/tasks"]
    C --> B[("SQLite 队列 · PENDING")]
    DB{"Worker 启动预检数据库"} -->|失败| DBError["列出故障并退出，不领取"]
    DB -->|通过且只检查数据库| DBOnly["输出路径并退出"]
    DB -->|通过且正常运行| M["1 · 初始化执行器，调用 run_once"]
    M --> R["2 · _claim_one"]
    B -->|读取已有步骤| Q
    R --> Q["3 · next_step<br/>选最早可领取的步骤"]
    Q -->|有候选| Check{"模型预检通过或允许跳过？"}
    Check -->|否| Fault["抛出 ExecutorUnavailableError，尚无租约"]
    Check -->|是| L["4 · claim 取得写锁并复查"]
    Q -->|无候选| Idle["IDLE"]
    L -->|已被领取| Conflict["CLAIM_CONFLICT"]
    L -->|首次领取| T["5 · state.transition<br/>PENDING + CLAIMED → EXECUTING"]
    T --> U["写入步骤、任务和事件"]
    L -->|重试、修复或过期接管| U
    U -->|写入失败| E["回滚并抛出错误"]
    U -->|提交成功| G["6 · get 重读并核对租约"]
    G -->|快照或身份异常| Bad["抛出 WorkflowDataError"]
    G -->|票据失效| Lost["LEASE_LOST"]
    G -->|有效| S["返回 ClaimedStep，启动心跳"]
    S --> P{"_process · 根据最新登记决定"}
    P -->|初次或安全重试| Exec["执行一次 Agent"]
    P -->|未知、证据不足或次数用尽| Hold["准备暂停或受阻"]
    P -->|旧成功且产物吻合| Recover["准备补交原轮次"]
    Exec -->|取得结果或中断| Stop
    Recover --> Stop
    Hold --> Stop["停止心跳，等待线程退出"]
    Stop -->|时钟或续租异常| Broken["抛出 LeaseRenewalError"]
    Stop -->|无有效票据| Lost
    Stop -->|最新票据| Route{"本次提交方式"}
    Route -->|已登记的失败| Fail["record_failure_outcome"]
    Fail -->|失效| Lost
    Fail -->|明确可重试且有余额| Retry["RETRY_SCHEDULED"]
    Fail -->|结果未知| Paused
    Fail -->|明确拒绝或耗尽| Blocked
    Blocked -->|只有已核实的安全拒绝且有预算| User["修正配置，前端确认重试"]
    User -->|版本与权限通过，原步骤回到 PENDING| Q
    Route -->|旧成功| Adopt{"adopt 成功？"}
    Adopt -->|否| Lost
    Adopt -->|是| F
    Route -->|普通结果| F{"finish 是否成功提交？"}
    F -->|否| Lost
    F -->|是| OK{"本次提交的事件"}
    OK -->|PATCH_READY| Completed["COMPLETED"]
    OK -->|EXECUTION_BLOCKED| Blocked["BLOCKED"]
    OK -->|无事件，记录 STEP_PAUSED| Paused["PAUSED"]
```

### 如何判断领取成功

首次领取后在 `work` 中应看到任务阶段 `EXECUTING`、版本 `2`，步骤状态 `RUNNING`、`owner=worker-01`、`epoch=1`。看板时间线为 `SUBMITTED → CLAIMED`。过期接管会沿用原步骤编号并递增 `epoch`。自研执行器默认租期为 30 秒，DeepSeek 的租期为请求超时加 60 秒。断点停留太久可能导致核验时租约已过期。

**先调试一次 [finish 的成功分支](next-steps.md)。** 首轮成功后重新查询任务，检查 `external_session_id`。有可核验的候选时，`finish` 会登记验收步骤。仅有完整回答时，任务会进入 `BLOCKED`。对应的调度结果分别是 `COMPLETED` 和 `BLOCKED`。

<a id="outcomes"></a>

### 如何区分调度结果、任务状态和故障

[WorkerOutcome](../src/agent_workflow/workflow/execution/contracts.py) 只描述本次 `run_once` 发生了什么。数据库仍使用原来的任务阶段、步骤状态和事件。`finish` 保留布尔返回值，只回答这张票据是否成功提交。

| 返回值 | 已经领到过票据 | 本次结果已提交 | 典型情况 |
| --- | --- | --- | --- |
| `IDLE` | 否 | 否 | 没有匹配当前配置的候选 |
| `CLAIM_CONFLICT` | 否 | 否 | 读到候选后，另一名 Worker 先领走 |
| `LEASE_LOST` | 是 | 否 | 快照已过期、续租返回空票据或最终提交被拒绝 |
| `COMPLETED` | 是 | 是 | 可信候选已落库，任务进入 `VERIFYING`，仍需验收 |
| `BLOCKED` | 是 | 是 | 有回答但无可验收提交，已写 `EXECUTION_BLOCKED` |
| `PAUSED` | 是 | 是 | 结果不确定或缺少恢复证据，已写 `STEP_PAUSED`。任务阶段保持原值 |
| `RETRY_SCHEDULED` | 是 | 是 | 安全失败且有剩余尝试，步骤回到 `PENDING`，到期后重新竞争 |

`WorkerOutcome` 是字符串枚举。七个成员在 Python 条件表达式中都是真值，旧的 `if runner.run_once(...)` 会把空闲也当成成功。调用方应显式比较枚举，测试使用 `assertIs`。

```python
from agent_workflow.workflow.execution.contracts import WorkerOutcome

outcome = runner.run_once("worker-01")
if outcome is WorkerOutcome.COMPLETED:
    print("本步骤已完成，请检查下一阶段")
elif outcome is WorkerOutcome.PAUSED:
    print("本步骤已暂停，先核对上一次执行证据")
```

**从哪里抛出，在哪里处理？** [异常定义](../src/agent_workflow/workflow/domain/errors.py)集中声明能安全展示的错误。底层保留异常链。命令入口对已知故障记录一次错误，调试时在抛出位置查看 `__cause__`。无法预料的程序异常保留原始堆栈。

<a id="traceback"></a>

### 为什么原来只有 SQLITE_ERROR，怎样从日志找到出错行

`logger.error("数据库异常 | %s", type(exc).__name__)` 只会输出传入的字符串。`raise SystemExit(1) from exc` 保留了原异常，但 Python 遇到 `SystemExit` 会按退出码结束进程，不会自动打印原异常。另一种情况发生在 `run_once` 把中断转为 `PAUSED` 时，命令入口接下来只能看到枚举。

**由最终处理这次异常的代码记录堆栈。** 只负责向上传递时用 `raise`。如果需要补充业务含义，用 `raise ... from exc` 保留根因。在决定退出、返回业务结果或等待重试时记录一次。

```mermaid
flowchart TD
    Raise["SQLite、模型探测、SDK 或心跳出错"] --> Translate{"是否要换成业务异常"}
    Translate -->|需要| Cause["raise 业务异常 from exc"]
    Translate -->|原样传播| Propagate["保留原异常和 traceback"]
    Translate -->|探测返回可缓存结果| Probe["只保留脱敏后的堆栈文本"]
    Cause --> Boundary{"最终由谁处理"}
    Propagate --> Boundary
    Probe --> Boundary
    Boundary -->|已知启动或运行故障| Main["main 记录堆栈，退出 1"]
    Boundary -->|业务中断| Once["run_once 记录任务标识与堆栈，再按租约决定能否提交"]
    Boundary -->|可恢复的探测或锁竞争| Poll["PollingWorker 记录堆栈，退避后重查"]
    Boundary -->|API 已处理的数据库不可用| Api["服务端记录堆栈，浏览器只收到 503 摘要"]
```

[exception_trace](../src/agent_workflow/workflow/diagnostics.py) 按根因到外层的顺序展示各段调用栈。每段从上往下读，最后一个 `File` 是该段实际抛出的位置。遇到 `no such column: s.next_retry_at`，先定位 `_find_candidate` 的查询，再核对 Worker 启动时打印的库路径。表结构不匹配通常会被启动预检提前发现。

在 PyCharm 中可以按以下顺序定位。

1. 看第一段异常类型和最下面的项目代码行，点击文件路径跳转。随后看外层怎样处理它，例如心跳线程在 `_renew_loop` 收到数据库异常，主线程在 `stop` 抛出 `LeaseRenewalError`。
2. 执行中断时用 `run_id`、`step_id`、`epoch` 和可用的 `invocation_id` 对照执行日志。收到异常时可能仍在续租，最终是否已提交要看后续调度结果。正常的 `IDLE`、竞争失败或证据不足没有 Python 异常，不编造堆栈。
3. 在 `except` 中打断点，展开 `exc.__cause__` 或 `exc.__context__` 查看原异常。配置、SDK 和 HTTP 错误原文可能包含凭据。默认日志不展示第三方错误正文、源码行或局部变量，也不把堆栈写入任务表。远端服务若只返回错误码，本地只能定位到收到错误和抛出异常的地方。

在 `agent-workflow/` 运行下面的命令可复现缺库错误。路径应指向不存在的文件，命令不会创建数据库或调用模型。

```sh
./infra/start.sh worker --check-db --database /tmp/agent-workflow-missing-example.sqlite3
```

### 各类故障的处理规则

| 错误 | 触发位置 | 上层行为 |
| --- | --- | --- |
| `ConfigurationError` | 配置无效、运行时缺失、会话库隔离要求不满足 | 启动失败，修正配置后再运行 |
| `DatabaseCheckError` | 文件缺失、表结构不匹配、完整性异常或无法申请写事务 | 打印实际路径及诊断，停止启动，不调用 SDK |
| `ExecutorUnavailableError` | `ensure_ready` 发现检查失败，含命中失败缓存 | 跳过领取，单次命令退出 1。常驻模式只对可恢复的探测错误等待重查 |
| `WorkflowDataError` | 已有票据，却找不到任务、步骤或身份不匹配 | 停止，禁止用可疑票据写入。领取事务可能已提交，需核对现场 |
| `LeaseRenewalError` | 心跳线程出现数据库异常或停止时读时钟出错 | `join` 后在主线程抛出，保留原始原因，禁止 `finish` |
| `AttemptInterrupted` | 已登记的业务输入缺少可信回执或有明确失败证据 | 终止心跳后提交失败事务，按是否确定可重做及剩余次数分流 |
| 其他 `ExecutionInterrupted` | 创建会话失败或执行凭据冲突 | 转为带脱敏原因的暂停请求。有效票据提交后才返回 `PAUSED` |
| `sqlite3.Error` | 查询、领取或提交失败 | 原事务回滚。打印堆栈、SQLite 错误码，以及可安全展示的缺表、缺列或缺索引提示。常驻模式仅对锁竞争退避 |
| 其他错误 | 处理逻辑的类型错误、未完成的方法等 | 停止心跳后原样传播。若清理也失败，将清理信息附在原异常的 `__notes__` 中 |

**同一次故障发生在哪一步很重要。** 模型列表返回 401 时，尚未 `claim`，不产生租约和尝试。若业务调用在 `begin` 后返回 401，DeepSeek 适配器会把最终事件中的安全错误码和 HTTP 状态交给 Worker。若事件证实首步请求被拒绝，尝试为 `FAILED`，任务进入 `BLOCKED`，修正配置后可按[手动重试流程](execution-journal.md#manual-retry)重新排队。无法确定工具是否执行时，时间线是 `STEP_PAUSED`，尝试为 `UNKNOWN`，任务保留 `EXECUTING`。若在提交失败前失租，[执行日志](execution-journal.md#latest)可能仍是 `STARTED`。不能据此自动重发。

单次命令正常返回任一枚举时退出码为 `0`，查看日志中的 `本轮调度结果` 区分业务结果。健康检查失败或已知系统故障退出 `1`。非法命令行参数由 argparse 返回 `2`。用[命令级测试](../tests/workflow/test_worker_outcomes.py)对比同一临时库中空队列与缺少密钥两种结果。

```sh
# 从 agent-workflow 目录运行。无需模型密钥，也不会写入开发数据库。
../.venv/bin/python -m unittest tests.workflow.test_worker_outcomes tests.workflow.test_health tests.workflow.heartbeat_lab -v
```

**断点 7**　在 `result = self._process(work)` 处展开 `work.step.kind`。按[分派流程图和引擎时序图](workflow-process.md)进入 `_execute`，返回后查看 `result.event`，再观察 `stop` 返回的票据，最后步入 `finish`。验收、常驻循环仍是后续设计。

## 1. 谁在轮询什么

| 参与者 | 读取什么 | 什么时候读 | 负责什么 |
| --- | --- | --- | --- |
| 浏览器 | FastAPI 的任务列表、详情、时间线 | 当前列表每 15 秒、详情每 8 秒，提交后立即重读 | 显示已提交到数据库的事实 |
| FastAPI | 任务与步骤快照 | 收到请求时 | 创建、查询，未来处理人工审批 |
| Worker | `workflow_steps` 联合 `workflow_runs` | 空闲建议每 1 秒一次，有进展立即找下一项 | 找到步骤、竞争领取、处理、提交证据 |
| 续租心跳 | 当前运行步骤的租约 | 只在耗时步骤执行期间，建议每 10 秒一次 | 保持本次执行权，不领取其他工作 |
| `engine.run` | 当前会话的消息 | 一轮中每次 `model.decide` 前 | 执行模型与工具循环，返回含最终回答的 `EngineResult` |

**为什么轮询步骤表？** `workflow_runs.status` 表示整张卡的阶段，`workflow_steps.status` 表示一次具体工作能否被领取。首次提交时二者都叫 `PENDING`。第一次测试失败后，卡片可以已经是 `EXECUTING`，而新建的 `execute-2` 仍为 `PENDING`。只查待执行的卡片会漏掉修复和验收。

`workflow_outbox` 保存可追溯的事件，`SUBMITTED` 表示任务已提交。执行权由步骤租约决定。第一版只从步骤表调度，不再从 Outbox 启动第二次执行。

```mermaid
flowchart LR
    UI["浏览器看板"] -->|提交与查询| API["FastAPI 进程"]
    API --> Board["LocalTaskBoard"]
    Board --> Tasks["SQLiteTaskStore"]
    Tasks <--> DB[("Workflow 任务库")]
    subgraph Worker["目标架构 · 独立常驻 Worker 进程"]
        Poll["PollingWorker"] --> Runner["DefaultWorkflowRunner"]
        Runner --> Store["SQLiteWorkerStore"]
        Store -->|首次领取或完成事件| State["transition"]
        Runner -->|EXECUTE| Executor["HarnessExecutor"]
        Runner -->|VERIFY| Verify["Verifier"]
        Runner --> Heart["LeaseHeartbeat"]
        Heart -->|renew| Store
    end
    Store <--> DB
    Executor --> Journal["ExecutionJournal"]
    Journal <--> DB
    Executor --> Client["公共 AgentClient"]
    Client -->|ds_v1| DSH["DeepSeek Harness"]
    Client -->|codex_v1| CX["Codex"]
    Client -->|local_v1| SDK["HarnessSession.run"]
    SDK --> Engine["engine.run"]
    Engine --> Model["Model.decide 与受控工具"]
    SDK --> Session["SessionManager"]
    Session <--> SessionDB[("独立的 Harness 会话库")]
```

建议先让 FastAPI 和 Worker 使用两个独立进程，复用 [application.toml](../config/application.toml) 的 `workflow.data_root` 下的同一份 `workflow.sqlite3`。这样浏览器关闭、API 热重载、Worker 重启都不会自动删除任务。先使用现有 SQLite 和标准库，不额外引入消息队列。不要把无限循环放在路由函数或模块顶层。未来若改成多个服务实例，仍需保留原子领取和失租保护。

## 2. 先认识调用链里的对象

| 文件 | 类或方法 | 你要补的职责 |
| --- | --- | --- |
| [sqlite_tasks.py](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) | `SQLiteTaskStore.create / get / _transaction` | 已实现，先读这些方法。沿用已有连接和事务管理 |
| [store.py](../src/agent_workflow/workflow/domain/store.py) | `WorkerStore`、`Lease`、`RunSnapshot`、`StepResult` | Worker 仅依赖调度所需的仓储协议和数据，不依赖看板接口 |
| [sqlite_worker.py](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | `SQLiteWorkerStore` | 已有 `next_step / claim / renew / finish`。复习[续租和提交共用的票据条件](workflow-recovery.md#renew) |
| [state.py](../src/agent_workflow/workflow/domain/state.py) | `transition` | 接收状态和事件枚举，返回下一状态枚举，不读写数据库 |
| [contracts.py](../src/agent_workflow/workflow/execution/contracts.py) | `WorkflowRunner`、`AgentExecutor`、`Verifier`、`AgentResult` | 调用方依赖的协议和返回对象，协议里的 `...` 保留 |
| [health.py](../src/agent_workflow/workflow/execution/health.py) | `HealthMonitor`、`check_model_service` | 控制领取前的检查频率，验证凭据和模型列表，不发送推理请求 |
| [deepseek.py](../../agent-harness/src/agent_harness_sdk/providers/deepseek.py) | `DeepSeekAgentClient` | 设置会话权限、调用供应商、解析回执与用量 |
| [scheduling/runner.py](../src/agent_workflow/workflow/scheduling/runner.py) | `DefaultWorkflowRunner`、`ClaimedStep` | 处理一次领取，取新快照，分派步骤，提交结果 |
| [worker.py](../src/agent_workflow/workflow/worker.py) | `main` | 解析配置、检查数据库、装配执行器，选择单次调度或持续轮询 |
| [scheduling/polling.py](../src/agent_workflow/workflow/scheduling/polling.py) | `PollingWorker` | `--watch` 外层循环与故障退避 |
| [scheduling/heartbeat.py](../src/agent_workflow/workflow/scheduling/heartbeat.py) | `LeasePolicy`、`LeaseHeartbeat` | [续租与停止心跳](workflow-recovery.md#heartbeat) |
| [executor.py](../src/agent_workflow/workflow/execution/executor.py) | `HarnessExecutor`、`CandidateReader` | 调用公共 SDK，检查返回的会话和轮次，核实候选 |
| [harness/sdk.py](../../local-harness/src/agent_harness/harness/sdk.py) | `Harness`、`AgentHarness` | 创建或恢复 [HarnessSession](../../local-harness/src/agent_harness/harness/session.py)，由句柄运行引擎、校验本轮并返回 `RunResult` |
| [engine.py](../../local-harness/src/agent_harness/engine.py) | `run` | 已实现，按原签名复用，不接收租约或工作流状态 |

**方法写在哪里？** 例如 `WorkflowRunner.run_once` 是约定，真正手写的位置是 `DefaultWorkflowRunner.run_once`。实现类只要满足协议签名即可。`SQLiteWorkerStore` 继承普通类 `SQLiteTaskStore` 是为了复用已有方法。它支持 Worker 所需的最小协议，当前不负责批准和远端写入。

### 第一次调试时看哪些返回值

| 调用位置 | 返回类型 | 在断点里检查什么 |
| --- | --- | --- |
| `next_step` | `WorkflowStep 或 None` | 应该看到 execute-1。查到这一行时还没有执行权 |
| `health.ensure_ready(executor)` | `None` 或抛出异常 | 有候选才检查，失败时观察诊断信息和缓存到期时间 |
| `claim` | `Lease 或 None` | 拿不到票据时，后续模型调用次数应为零 |
| `get` | `RunSnapshot 或 None` | 实际任务版本等于票据版本，在步骤集合中找到刚领取的步骤 |
| `_claim_one` | `ClaimedStep 或 WorkerOutcome` | 将票据、最新快照和匹配的步骤交给调度器 |
| `renew` | `Lease 或 None` | 续租后使用最新票据。失租时停止提交，禁止自行重试 |
| `engine.run` | `EngineResult` | 引擎生成的轮次号、回答、结束原因与调用次数 |
| `HarnessSession.run` | `RunResult` | 会话、真实轮次与回答，不包含任务状态或 Git 候选 |
| `HarnessExecutor.execute` | `AgentResult` | 回答、轮次、可选候选是否来自同一次执行 |
| `_process` | `StepResult` | 应提交哪个事实事件，以及能证明该事件的证据 |
| `finish` | `bool` | 有效票据提交一次为真，旧票据和重复结果为假 |
| `run_once` | `WorkerOutcome` | 区分七种调度结果。检查、数据、续租和数据库故障向外抛出 |

```mermaid
classDiagram
    class WorkerStore {
        <<interface>>
        next_step()
        claim()
        get()
        renew()
        finish()
    }
    class WorkflowRunner {
        <<interface>>
        run_once() WorkerOutcome
    }
    class AgentExecutor {
        <<interface>>
        initialize()
        health_check()
        execute()
        close()
    }
    class HealthMonitor {
        ensure_ready(executor)
    }
    class DefaultWorkflowRunner {
        run_once()
        _claim_one()
        _process()
        _build_prompt()
        _execute()
        _verify()
    }
    class PollingWorker {
        run_forever()
    }
    SQLiteTaskStore <|-- SQLiteWorkerStore
    WorkerStore <|.. SQLiteWorkerStore
    WorkflowRunner <|.. DefaultWorkflowRunner
    AgentExecutor <|.. HarnessExecutor
    HarnessExecutor --> AgentClient
    AgentClient <|.. DeepSeekAgentClient
    AgentClient <|.. CodexAgentClient
    AgentClient <|.. LocalAgentClient
    DefaultWorkflowRunner --> HealthMonitor
    HealthMonitor --> AgentExecutor
    PollingWorker --> WorkflowRunner
    DefaultWorkflowRunner --> WorkerStore
    DefaultWorkflowRunner --> AgentExecutor
    DefaultWorkflowRunner --> Verifier
    DefaultWorkflowRunner --> LeaseHeartbeat
    HarnessExecutor --> CandidateReader
    LocalAgentClient --> AgentHarness
```

## 3. 一次轮询到底做几件事

[PollingWorker](../src/agent_workflow/workflow/scheduling/polling.py) 已实现串行轮询。默认命令只执行一次 `run_once`，`--watch` 会持续领取。常驻宿主须先初始化执行器，循环退出后在 `finally` 中关闭。入口按 `StepKind` 装配所有步骤。重试时间保存在队列中。[已核实的旧成功](execution-journal.md#adoption)只补交候选，证据不足时暂停。

```mermaid
flowchart TD
    A{"收到停止信号？"} -->|是| End["退出循环，宿主释放资源"]
    A -->|否| B["run_once 从队列查找一个步骤"]
    B -->|COMPLETED 或 BLOCKED 或 PAUSED 或 RETRY_SCHEDULED| A
    B -->|IDLE 或 CLAIM_CONFLICT 或 LEASE_LOST| Idle["等待 idle_wait_ms 或停止信号"]
    B -->|ExecutorUnavailableError| Temp{"探测可重试？"}
    B -->|SQLite 操作异常| Busy{"SQLITE_BUSY 或 SQLITE_LOCKED？"}
    Temp -->|是| Backoff["记录原因，等待 error_wait_ms 或停止信号"]
    Busy -->|是| Backoff
    Temp -->|否| Fail["异常传播给宿主"]
    Busy -->|否| Fail
    B -->|其他异常| Fail
    Backoff --> A
    Idle --> A
```

### 外层循环只管调度节奏

`PollingWorker.run_forever(stop)` 接收 `threading.Event`。每次调用 `runner.run_once(worker_id)` 时最多处理一个步骤，串行 Worker 不会在上一条尚未结束时重叠执行。`Event.wait` 接收秒，Worker 的等待参数使用毫秒。退避期间不会持有写锁。

| 结果 | 外层行为 | 原因 |
| --- | --- | --- |
| `COMPLETED / BLOCKED / PAUSED / RETRY_SCHEDULED` | 立即重新查队列 | 上一步的处理结果已提交，不直接重放 SDK 调用 |
| `IDLE / CLAIM_CONFLICT / LEASE_LOST` | 默认等 1 秒 | 避免空转或在失去执行权后立即争抢 |
| 可恢复的模型探测失败或 SQLite 锁竞争 | 默认等 5 秒再调度 | 每次从队列重新开始。健康检查缓存另有期限，未到期时不会重复探测 |
| `NotImplementedError`、非法事件、配置错误 | 明确暴露问题并停止调试 | 先修复实现，避免循环掩盖错误 |
| 收到停止信号 | 停止新领取，让在途工作清理心跳和连接 | 进程停机与用户拒绝任务的语义不同 |

这些数值是练习默认值，尚未写入配置文件。等待间隔必须为正整数毫秒。若接入的旧 Runner 仍返回布尔值，轮询器会抛 `TypeError`，避免无限空转。空闲周期影响发现任务的等待时间。若唯一的 Worker 正在工作，排队时间还取决于前一项何时完成。

### `next_step` 只查，`claim` 才授予执行权

从 `_claim_one` 步入 [SQLiteWorkerStore 领取练习](workflow-claim.md)。对照三张表验证 `__init__ → next_step → claim`，在两个独立连接上复现一次竞争，确认只有一张有效票据。下面的表列出各阶段允许领取的步骤。

先过滤本进程支持的步骤类型，再按稳定顺序取一项。第一版只支持 `EXECUTE`。没有验收器时让 `VERIFY` 留在队列，避免领到后无处处理。实现验收器以后再在装配时开放 `VERIFY`。

| 任务状态 | 步骤 | 步骤状态 | 应如何处理 |
| --- | --- | --- | --- |
| PENDING | execute-1 | PENDING | 首次领取，提交 CLAIMED |
| EXECUTING | execute-1 | RUNNING 且未到期 | 跳过 |
| EXECUTING | execute-1 | RUNNING 且已到期 | 可竞争接管。增加 epoch，先核对上一次尝试 |
| EXECUTING | execute-2 | PENDING | 领取修复步骤，无需再次发 CLAIMED |
| VERIFYING | verify-1 | PENDING | 仅已装配验收器的 Worker 可领 |
| WAITING_APPROVAL | 无 | 无 | 等待用户，不反复调用模型 |
| BLOCKED、READY、CANCELLED | 残留旧步骤 | 任意 | 不领取，检查数据一致性 |
| DELIVERING、UNKNOWN | 交付或核对 | 任意 | 超出本次 Worker 范围，交给后续交付练习 |

同一任务串行处理。存在 RUNNING 步骤时不能领取同任务的另一个步骤。到期只允许接管原步骤。多条记录同时满足时，可以按步骤的 `created_at`、`run_id`、`step_id` 升序。优先级排序可以以后再加。

## 4. transition 放在哪里

**把状态机调用放在写事务中。** 首次领取前要读取数据库中的当前状态，完成时又要基于当前状态与实际证据计算下一步。查询到候选时的快照可能已经过期，不能取它做最后决定。

```mermaid
sequenceDiagram
    participant W as DefaultWorkflowRunner
    participant S as SQLiteWorkerStore
    participant T as transition
    participant A as HarnessExecutor
    participant J as ExecutionJournal
    participant K as AgentHarness 与 HarnessSession
    participant E as engine.run
    participant H as SessionManager
    W->>S: next_step 查到 execute-1
    opt 自动检查开启且缓存失效
        W->>A: 通过 HealthMonitor 调用 health_check
        A-->>W: 检查通过，继续竞争领取
    end
    W->>S: claim 申请执行权
    rect rgb(235, 240, 250)
        Note over S,T: 事务 A 取得写锁并重读任务与步骤
        S->>T: PENDING + CLAIMED，修复余额 1
        T-->>S: EXECUTING
        S->>S: 更新步骤、版本、租约与事件，提交
    end
    S-->>W: Lease，epoch 1，run_version 2
    W->>S: get 重新读取快照
    S-->>W: RunSnapshot
    W->>A: execute，传入已领取的任务和步骤
    A->>K: 首次创建，后续用 external_session_id 恢复
    K-->>A: SDK 句柄
    A->>J: 登记 STARTED 与句柄 ID
    A->>K: session.run(prompt)
    K->>H: 打开主会话，记录原消息数
    K->>E: 传入模型、工具、会话和上下文
    E-->>K: EngineResult
    K->>H: 校验引擎返回的 turn_id，正常退出并保存
    K-->>A: RunResult
    A->>A: 从受控工作区核对候选
    A->>J: 原子确认 COMPLETED、可用引用与首次会话绑定
    A-->>W: AgentResult
    W->>S: finish 提交票据和 StepResult
    rect rgb(235, 246, 237)
        Note over S,T: 事务 B 重读租约、状态和证据
        alt 有效候选
            S->>T: EXECUTING + PATCH_READY
            T-->>S: VERIFYING
            S->>S: 保存候选，完成 execute-1，创建 verify-1
        else 正常回答但无候选
            S->>T: EXECUTING + EXECUTION_BLOCKED
            T-->>S: BLOCKED
            S->>S: 保存原因，不创建验证步骤
        end
        S->>S: 版本递增，追加时间线事件，提交
    end
    S-->>W: True
```

### 事务 A · 领取

1. `next_step` 读完就释放连接。`claim` 使用 [SQLiteTaskStore._transaction](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 的写事务，先取得 SQLite 写锁。进入事务后再次读取同一任务和步骤。检查阶段、支持类型、是否已有其他活跃步骤、当前持有人及到期条件。
2. 条件领取必须限定任务号、步骤号、可领取状态和原代次。只能有一个赢家。第一次领取首个步骤时，用刚读到的 `WorkflowRun` 调用 `next_state = transition(run.status, WorkflowEvent.CLAIMED, retries_left=run.retries_left)`。从 `WorkflowState.PENDING` 进入 `WorkflowState.EXECUTING` 不消耗修复次数。写入 SQLite 时用 `next_state.value`。
3. 步骤变为 `RUNNING`，写入 `owner`、递增后的 `epoch`、`lease_until`。同一事务内更新任务状态和版本，并登记事件。任何一处出错都要回滚。若前面已修改行，简单提前返回可能导致上下文管理器提交部分结果。
4. 提交成功才能把 `Lease` 交给 Runner。Runner 调用 `get` 重读快照，再按票据精确找出这一步。若票据或任务版本已失效，就不要进入引擎。

**连接细节**　当前 `get` 自己会打开读事务。在 `claim` 或 `finish` 的写事务内部使用同一条连接核对数据，避免另开连接读到提交前的旧值。`now` 应尽量接近实际校验时刻。若获取写锁等待了很久，应放弃陈旧时间并重新取时，或在持锁后通过可注入时钟再次核对。不要用领取前的时间检查完成时的有效期。

### 两次事务之间 · 一次 Agent Loop

[执行器](../src/agent_workflow/workflow/execution/executor.py) 只向 [SDK](../../local-harness/src/agent_harness/harness/sdk.py) 传入提问和可选工作区，恢复时提供 SDK 自己的编号。SDK 负责准备 [引擎](../../local-harness/src/agent_harness/engine.py) 的参数。手写顺序见[练习 E](workflow-process.md#harness)。这里没有工作流写锁。会话保存、摘要保存和心跳各有自己的短事务。

| 输入或输出 | 从哪里取得 | 注意点 |
| --- | --- | --- |
| `prompt` | `_build_prompt` 读取标题、验收条件和任务目标 | 修复轮附上匹配候选的失败断言。历史由上下文管理器准备 |
| `model` | 按统一配置由 [create_model](../../local-harness/src/agent_harness/models/factory.py) 创建 | SDK 优先使用注入的模型，未注入时才按配置选择 |
| `tools` | [ToolRegistry.tools](../../local-harness/src/agent_harness/tools/registry.py) | 模型声明的工具与可执行工具来自同一注册表。项目工作区隔离尚待接入 |
| `session` | [SessionManager.open](../../local-harness/src/agent_harness/session/manager.py) 使用 SDK 的 `session.id` | SQLite 且启用自动保存。每次修复打开同一个主会话 |
| `context_manager` | [ContextManager.open](../../local-harness/src/agent_harness/context/manager.py) | 每次模型请求前由引擎调用 `build` |
| `max_steps / timeout` | `settings.agent` | 分别限制单轮模型决策次数和同步调用边界的时间预算 |
| `answer` | `EngineResult.answer`，经 SDK 转为 `RunResult.final_response` | 只说明本轮对话已经结束 |
| `turn_id` | 从 `EngineResult` 取得，使用 `snapshot(start)` 核对 | 新增的首条 user 消息和本轮其余消息应共用真实轮次号 |
| `candidate` | `CandidateReader.find` 核对工作区产物 | 检查任务、步骤和完整 SHA。候选缺失时不能宣称可以验收 |

**当前项目最容易踩的坑**　[默认工具注册表](../../local-harness/src/agent_harness/tools/bootstrap.py) 目前只有磁盘容量查询工具。它不会生成 Git 提交。即使模型给出漂亮的修复建议，这套代码交付流程也应由 `EXECUTION_BLOCKED` 进入 `BLOCKED`。先验证这一条真实路径，就能练习从 PENDING 到一次完整的引擎调用。之后再提供受控候选读取器，验证进入 `VERIFYING` 的路径。

### 事务 B · 完成

`finish` 先检查 `run_id + step_id`、步骤仍为 `RUNNING`、`owner`、`epoch`、有效期和 `run_version`。检查通过后核对结果与步骤的对应关系。失效或已提交的票据返回 `False`，不能再改候选、写事件或扣预算。

| 当前任务阶段 | 已核实的结果 | 交给 transition 的事件 | 同一事务内的处理 |
| --- | --- | --- | --- |
| EXECUTING | 有本轮轮次号和当前步骤的有效候选 | PATCH_READY | 先存候选再更新任务指针，进入 VERIFYING，新增 verify 步骤 |
| EXECUTING | 无有效候选或执行明确受阻 | EXECUTION_BLOCKED | 进入 BLOCKED，记录脱敏原因，有已保存的轮次才关联 |
| VERIFYING | 当前候选的必测项齐全且通过 | VERIFIED | 存报告，进入 WAITING_APPROVAL，无待领取步骤 |
| VERIFYING | 验收确认失败，余额大于 0 | TEST_FAILED | 进入 EXECUTING，余额减一，安排下一次修复 |
| VERIFYING | 验收确认失败，余额为 0 | TEST_FAILED | 进入 BLOCKED，不再创建新执行步骤 |
| 任一在途阶段 | 基础设施故障或无法确定上次副作用 | 无，`event=None` | 保留证据，步骤标记 FAILED 并暂停，不推进任务阶段、不消耗修复次数 |

`event=None` 是手写练习中的暂停约定。任务阶段可能仍是 `VERIFYING` 或 `EXECUTING`，看板要结合步骤的 `FAILED` 和错误判断。这种情况需要人工核实，未来可以扩展专用的暂停与恢复事件。非法的状态与事件组合应报错并回滚。

步骤的成功与业务结果也要分开。验证器正确执行并发现缺陷时，步骤可为 `SUCCEEDED`，报告为 `FAIL`。完成后要同时释放 `owner` 和 `lease_until`，保留 `epoch`。一次成功提交更新一次任务版本和事件序号。步骤和事件全部落库后，下一次 `run_once` 才有机会领取后继步骤。

## 5. 用一张任务卡核对数据库变化

下面是**教学推演**，使用任务 17、Workflow 编号 s17、SDK 会话 sdk-90、初始修复余额 1。假设每次领取和完成各增加一次版本，续租不改版本。`t1` 和 `t2` 代表引擎生成的不同轮次号。示例覆盖开启验收以后的目标行为。

| version | 操作 | 任务状态 | 当前步骤与结果 | 余额 | 调用引擎 |
| ---: | --- | --- | --- | ---: | --- |
| 1 | API 提交 | PENDING | execute-1 待执行 | 1 | 无 |
| 2 | 首次 claim，触发 CLAIMED | EXECUTING | execute-1 运行中，epoch 1 | 1 | 提交后执行 t1 |
| 3 | finish，PATCH_READY | VERIFYING | execute-1 完成，候选 A，verify-1 待领取 | 1 | 无 |
| 4 | 领取 verify-1 | VERIFYING | verify-1 运行中 | 1 | 无 |
| 5 | finish，TEST_FAILED | EXECUTING | A 在 20 GiB 处失败，execute-2 待领取 | 0 | 无 |
| 6 | 领取 execute-2 | EXECUTING | execute-2 运行中，自己的 epoch 从 1 起 | 0 | 提交后执行 t2 |
| 7 | finish，PATCH_READY | VERIFYING | 候选 B，verify-2 待领取 | 0 | 无 |
| 8 | 领取 verify-2 | VERIFYING | verify-2 运行中 | 0 | 无 |
| 9 | finish，VERIFIED | WAITING_APPROVAL | 报告绑定 B，等待人工决定 | 0 | 无 |

版本 4、6、8 有领取记录，不再向状态机发送 `CLAIMED`。可以用 `STEP_CLAIMED`、`STEP_RECLAIMED` 等描述性事件记录时间线。它们与 `SUBMITTED` 一样，不属于 [WorkflowEvent](../src/agent_workflow/workflow/domain/state.py)，不要传给 `transition`。

若切回现有默认工具，版本 3 会变成 `BLOCKED`。此时没有 verify-1，空闲 Worker 不应该反复请求模型。

## 6. 两个 Worker 同时查到一条记录

**B 领取成功后仍需核对 A 的执行记录。** 下图演示 A 未续租的情况。对照[续租与接管的两种顺序](workflow-recovery.md#takeover)和[中断重试决策图](workflow-recovery.md#recovery)，判断什么时候能再发一次请求。

设租期为 30 秒。下表使用相对时间，Worker 接口使用 Unix 毫秒。SQLite 用东八区的日期时间文本和三位毫秒尾数保存[租约截止时间](workflow-claim.md)。示例故意让 A 的心跳中断。

```mermaid
sequenceDiagram
    participant A as Worker A
    participant D as SQLite
    participant B as Worker B
    A->>D: next_step 读到 execute-1
    B->>D: next_step 也读到 execute-1
    A->>D: t=0 条件领取
    D-->>A: owner A，epoch 1，到期 t=30
    B->>D: t=1 再检查并竞争
    D-->>B: None，不得进入引擎
    Note over A,D: A 卡住，心跳未能续租
    B->>D: t=30 接管同一步
    D-->>B: owner B，epoch 2
    Note over B,D: 先核对 A 的会话与外部产物
    A->>D: t=35 带 epoch 1 提交
    D-->>A: False，禁止覆盖 B
    Note over A: 本次退出，不自行重试
```

- **到期边界**　`now < lease_until` 才有效。到期点相等时旧票据已经失效。不同步骤各自计数，进程重启恰好同名也要核对代次。
- **为什么心跳要独立**　当前 [Harness 配置](../../local-harness/config/application.toml) 的 `agent.timeout` 是 300 秒，模型单次请求超时是 60 秒。引擎在同步调用前后检查时间，不能强行中断阻塞的网络调用。30 秒租约可能在首轮请求中途到期。建议每 10 秒用独立连接续约。若 t=10 续租成功，截止点延至 t=40，epoch 和任务版本保持不变。
- **何时清理**　无论执行成功或异常，都要让心跳退出，取最后的有效票据，完成提交前重新读时钟。心跳失败时放弃结果提交，不能用新票据包装旧结果。
- **保证的范围**　租约能挡住过期的工作流写入。它不能撤销已经发送的模型请求、已经写入的工作区文件或已经自动保存的 Session。对于有外部副作用的工具，仍需操作去重、执行权校验和结果核对。

### 进程在不同时间崩溃

| 中断位置 | 存储中可能留下什么 | 恢复原则 |
| --- | --- | --- |
| 提交后、领取前 | 会话编号与 PENDING 步骤 | 下次轮询照常领取 |
| 领取后、引擎返回前 | RUNNING 步骤，可能已有外部改动 | 等租约失效，先按任务与步骤查工作区，证明可安全重做后再调用 |
| 会话保存后、finish 前 | 已有本轮消息，步骤的 turn_id 仍可能为空 | 不能用最后一条消息猜测归属。能核实则复用证据，否则暂停 |
| finish 成功后、Worker 收到结果前 | 步骤已完成，可能已有下一步 | 重新读取快照，旧票据不允许重复扣预算或再建步骤 |

当前 `engine.run` 内部生成 `turn_id`，`SessionManager` 自动保存与工作流提交分属不同事务。如果 SDK 已完成但工作流还未确认就崩溃，`workflow_agent_turns` 会停在 `STARTED`。通过 `sdk_session_id` 追查该次执行，先人工核对，禁止自动重发。

<a id="worker-tests"></a>

## 7. 按什么顺序手写和自测

在 `agent-workflow` 目录一次跑一组。[入口测试](../tests/workflow/test_workflow_worker.py)覆盖真实提交与领取、已有任务隔离和租约复核。[仓储测试](../tests/workflow/test_workflow_lease.py)使用独立临时库验证候选查询、并发领取和回滚。

```sh
../.venv/bin/python -m unittest tests.workflow.test_workflow_worker -v
../.venv/bin/python -m unittest tests.workflow.test_workflow_lease.NextStepTests.test_empty_queue_returns_none -v
../.venv/bin/python -m unittest tests.workflow.test_workflow_lease.NextStepTests.test_two_workers_can_read_the_same_step_without_claiming_it -v
../.venv/bin/python -m unittest tests.workflow.test_workflow_lease.ClaimTests -v

../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests -v

# 核对独立心跳与 run_once 的提交顺序。
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests -v
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.RunnerHeartbeatTests -v
```

| 顺序 | 动手位置 | 测试输入与预期 |
| --- | --- | --- |
| 1 | `main → run_once → _claim_one` | 无候选时只查一次。未领到时多一次 `claim`。两种情况都不执行、不提交 |
| 2 | [SQLiteWorkerStore.__init__、next_step](../src/agent_workflow/workflow/persistence/sqlite_worker.py) | 空库返回 `None`。提交后连续查两次都读到 `execute-1`，任务版本仍为 1 |
| 3 | `claim → transition`，回到 `_claim_one → get` | 两个连接只有一人领到。赢家看到 `EXECUTING`、`RUNNING` 和版本 2。若新快照已失效，放弃执行 |
| 4 | `_process → _execute` 和 [HarnessExecutor](../src/agent_workflow/workflow/execution/executor.py) | 用临时会话和固定模型返回 `Call`、`Answer`，核对四条消息同属一轮。能区分有无候选 |
| 5 | `finish` 返回到 `run_once` | `finish` 成功提交受阻事件后，`run_once` 返回 `BLOCKED`。提交被拒绝则返回 `LEASE_LOST`。有候选时只产生一个 `verify-1` |
| 6 | [renew](workflow-recovery.md#renew) | 到期前 1 毫秒可延长，恰好到期时拒绝续租。B 接管后 A 不能覆盖 |
| 7 | [LeaseHeartbeat](workflow-recovery.md#heartbeat) | 慢调用期间按时续租，提交前等待心跳停止，检查最新票据 |
| 8 | 执行日志和[中断恢复](workflow-recovery.md#recovery) | B 核对旧尝试。已完成就恢复，未知就暂停，只有安全且有余额才重做 |
| 9 | `PollingWorker.run_forever` | 空闲等待可被唤醒，延迟重试到期前不领取 |
| 10 | 工作区隔离与 Harness 交接 | 按代次区分产物，确认旧调用已结束才交接，切换后不重置预算 |
| 11 | `_verify` 与修复、审批分支 | 启用 `VERIFY`。复盘同一会话、两个 turn、两次验收、一次预算扣减。验证步骤不调用模型 |

[运行时联调](../tests/workflow/runtime_lab.py) 向临时库提交一张卡并两次启动 Worker。首次写入受阻结果，第二次无工作可领，卡片数量、执行轮次和任务详情均保持不变。
