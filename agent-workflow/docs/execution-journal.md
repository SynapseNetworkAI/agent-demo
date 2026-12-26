# 第 06 题 · 记录每一次 Agent 尝试，恢复中断的步骤

[学习计划](python-agent-plan.md#worker-path) · [心跳与接管](workflow-recovery.md#recovery) · [建表 SQL](../sql/schema.sql) · [回归用例](../tests/workflow/test_execution_journal.py) · [手写练习](../tests/workflow/journal_lab.py)

[模型预检与手动重试](#manual-retry) · [手写顺序](#journal-path) · [直接开始 latest](#latest) · [三层重试](#retry-layers) · [503、429、401 回放](#harness-replay) · [重试判断图](#decisions)

**一张工单可以有多个步骤，一个执行步骤可以有多次尝试。** 遇到中断时先问“上一次请求有没有可能已经生效”。只有确认失败且安全重做，才需要判断还剩几次机会。

| 进度 | 可以观察到的行为 |
| --- | --- |
| 已可运行 | `begin` 支持首次和[重试登记](#retry-begin)。仓储测试已覆盖 `record_failure`、退避、[到期重领](#retry-queue)、再次登记和次数耗尽 |
| 已接通 | [run_once](../src/agent_workflow/workflow/worker.py) 停止心跳后，用最新票据提交失败、[采纳旧成功](#adoption)或提交普通结果 |
| 默认保护 | 两个 SDK 适配器在发送后超时、断连或缺少可信回执时记录 `UNKNOWN`。命令行暂未装配真实 Git 读取器，无法核实旧产物时暂停 |

<a id="manual-retry"></a>

## 仓库准备或模型调用失败时，什么时候点「手动重试」

假设 AG-17 使用 `ds_v1`。先看失败发生在领取之前还是之后。**领取前检查失败，只需修正配置并再次启动 Worker。只有已结束的失败步骤才需要重新排队。**

| 看见的现象 | 数据库里的事实 | 下一步 |
| --- | --- | --- |
| `GET /models` 成功，配置的名称没有精确匹配 `data[].id` | 还没取得租约，版本、代次和尝试数都不变 | 在 [application.toml](../config/application.toml) 使用实际模型 ID，例如 `deepseek-flash`。运行 `--check` 后再启动 Worker |
| 领取后拉取仓库失败，如 `Git fetch` 返回 128 | 工单 `BLOCKED`，执行步骤 `FAILED`，本次领取尚未登记 SDK 调用 | 核对仓库、目标分支和凭据，解决问题后从原任务详情点「手动重试」 |
| 首次请求被明确拒绝，且能证明没有调用工具 | 工单 `BLOCKED`，步骤 `FAILED`，尝试 `FAILED / SDK_REJECTED`，`retryable=0` | 修正配置，打开原卡片，点「手动重试」并确认 |
| 发出后超时、断连、已有工具调用或回执不完整 | 尝试 `UNKNOWN`，步骤 `FAILED`，工单仍为 `EXECUTING` | 暂停核查，单凭错误码和剩余次数无法授权重发 |
| SDK 已经返回成功但没有可验收的 Git 候选 | 尝试 `COMPLETED`，工单 `BLOCKED` | 核查产物和候选读取器。重复发送可能重复修改工作区 |
| 已用完本步骤的 `max_attempts` | 步骤已失败，尝试额度为零 | 按钮不可用，不能通过手动重试重置预算 |

### 一条请求如何经过看板、Worker 和数据库

```mermaid
flowchart TD
    A["Worker 找到候选"] --> B{"模型列表包含配置的精确 ID？"}
    B -->|否| C["报错退出，原步骤仍在队列中"]
    C -->|修正配置，重启 Worker| A
    B -->|是| D{"claim 在写锁内复查成功？"}
    D -->|否| E["停止，未取得租约"]
    D -->|是| W{"启动心跳，核对历史后准备工作区"}
    W -->|准备失败，持有效租约且尚未登记调用| M
    W -->|准备成功| F["begin → session.run"]
    F -->|成功| G["complete 后核验候选并 finish"]
    F -->|中断| H{"停止心跳后，最新票据仍有效？"}
    H -->|否| I["失租，禁止覆盖新持有人的结果"]
    H -->|是| J{"record_failure_outcome 按证据分流"}
    J -->|明确暂时失败，安全且有余额| K["自动退避，等待 next_retry_at"]
    K -->|到期| A
    J -->|结果未知| L["STEP_PAUSED，等待独立核实"]
    J -->|明确拒绝或次数耗尽| M["BLOCKED，记录脱敏原因"]
    L -->|旧会话证实首步拒绝| N{"有预算且允许人工重试？"}
    M --> N
    N -->|否| O["保留现场，不重放"]
    N -->|是| P["排除故障 → 详情 → 手动重试 → 确认"]
    P --> Q{"同一事务复查身份、版本、尝试和预算"}
    Q -->|冲突| R["409，刷新详情"]
    Q -->|通过| S["工单 EXECUTING，原步骤 PENDING，版本加一，写 MANUAL_RETRY"]
    S -->|下一次运行，强制重新预检| A
```

图中按启用在线检查的 `ds_v1`、首次执行或安全重试绘制。自动检查默认开启，普通步骤可以复用短期缓存。**人工重排的步骤强制刷新检查**，即使关闭普通自动检查也要通过。没有通过时保持排队，修好后直接重新启动 Worker，无需再次点击。

### Git 拉取失败时，为什么只改工单状态不够

以 AG-2 的 `execute-1` 为例。Worker 在 [工作区准备](../src/agent_workflow/workflow/worker.py)阶段失败，此时还没有进入 `ExecutionJournal.begin()`。如果只改工单状态，`next_step()` 仍会跳过标为 `FAILED` 的步骤。

1. **确认能重做**。详情查询和重试事务都使用 [manual_retry_allowed](../src/agent_workflow/workflow/recovery.py)。检查末步确实受阻、租约已释放、没有其他活动步骤或本步产物。当前代没有登记调用时，用 `RecoveryManager.decide()` 核对这一步的历史，只接受首次执行或已获准的重试。判断依据是执行记录，错误文案只供排查。
2. **原步骤重新排队**。`POST /api/tasks/2/retry` 带上 `request_id` 和页面看到的 `expected_version`。同一事务把工单从 `BLOCKED` 改为 `EXECUTING`，原步骤从 `FAILED` 改为 `PENDING`，清除当前错误与退避时间，保留时间线中的原错误。相同请求重发复用回执，另一请求使用旧版本会得到 409。
3. **复用 Worker**。页面显示「待执行」。下一次 `claim()` 把 `epoch` 从 1 增至 2。工作区准备成功后，`begin()` 才登记 `attempt_no=1`。若此前已有获准重试的调用，沿用它的记录和剩余预算。人工重排不增加验收修复次数，也不会制造一条 SDK 失败记录。

对应测试覆盖[本地 Git 拉取失败后重新开发](../tests/workflow/test_automated_delivery.py)和[两个请求并发重试](../tests/api/test_manual_retry.py)。

### 为什么同一个 HTTP 400 可能有两种结果

[DeepSeek 错误分类器](../src/agent_workflow/adapters/deepseek_failure.py) 从最终 `turn/end` 提取已知错误码、HTTP 状态、模型编号和中文提示。原始错误可能含凭据或业务内容，不能直接写入日志和看板。错误文案只帮助定位，重试资格由结构化事件决定。

- **能确定失败**。同一轮只有第 1 步，唯一的 `assistant/attempt` 仅包含失败结束帧，和终态错误完全一致。当前识别 `400 INVALID_REQUEST`、`401 AUTH`、`403 PERMISSION_DENIED`。先阻塞，等待提交人修正配置。
- **无法确定副作用**。例如第 1 步写了文件，第 2 步才收到 400。末次 HTTP 请求被拒绝，前一步的写入仍可能有效。出现工具调用、额外尝试、不完整或未识别的事件都继续暂停。

旧版曾把首轮拒绝写成 `UNKNOWN / INTERRUPTED`。[旧会话核实](../src/agent_workflow/adapters/deepseek_archive.py) 只对尚未绑定外部会话的第一次尝试读取该任务目录内对应的 `session.v4.jsonl.zstd`，复核会话号、工作区和完整事件。需要 API 进程能找到本机 `zstd` 命令。文件过大、缺失、损坏、格式不符或工具不可用时不开放重试。新执行记录无需读取归档。查看详情不改库，点击确认后才在事务中更正有确凿证据的尝试，原 `STEP_PAUSED` 事件仍可追溯。

### 用一组数据跟踪重试

| 动作 | version | 工单 / 步骤 | epoch | attempt_no |
| --- | ---: | --- | ---: | ---: |
| 提交 | 1 | PENDING / PENDING | 0 | 尚未登记 |
| A 领取并登记 | 2 | EXECUTING / RUNNING | 1 | 1 |
| 首步请求被拒绝 | 3 | BLOCKED / FAILED | 1 | 1 |
| 提交人确认重试 | 4 | EXECUTING / PENDING | 1 | 1 |
| B 重新领取 | 5 | EXECUTING / RUNNING | 2 | 仍是 1 |
| B 登记后准备发送 | 5 | EXECUTING / RUNNING | 2 | 2 |

[重试事务](../src/agent_workflow/workflow/sqlite_tasks.py) 在 `BEGIN IMMEDIATE` 内检查原提交人、请求编号、版本和[统一重试规则](../src/agent_workflow/workflow/recovery.py)。仅当本次领取登记了调用，才把已核实的失败标为可重做，解除该步骤未决记录的唯一约束。两种路径都会清空步骤当前错误和退避时间，写入事件。任一写入失败整批回滚。原任务、配置名、会话、步骤、失败原因、验收修复预算均保留。后续由 `RecoveryManager.decide` 和 `begin` 重新检查，只有 `begin` 才创建新尝试。

在 `agent-workflow/` 运行以下命令。第一条只查模型列表。第二条使用临时库测试并发和回滚。第三条会按正常队列领取一步，可能调用付费模型。

```bash
./infra/start.sh worker --profile ds_v1 --check
../.venv/bin/python -m unittest tests.api.test_manual_retry tests.api.test_legacy_retry tests.workflow.test_health tests.workflow.test_harness -v
./infra/start.sh worker --profile ds_v1
```

<a id="journal-path"></a>

## 第 06 题的调试顺序

先把一次失败完整记录下来，再开放自动重试。下面是学习顺序，源码注释里的练习编号沿用既有测试分组。例如 `PolicyTests` 同时覆盖第 5、6 步。

| 顺序 | 动手位置 | 这一阶段的验收点 |
| ---: | --- | --- |
| 1 | [ExecutionJournal.latest](#latest) | `LatestTests` 两条通过。返回最近一次真实登记 |
| 2 | [DeepSeek 错误解析](#harness-replay) | 读 `result.events`，区分中间的 429 和最终的 401，先看本次业务输入的终态 |
| 3 | [AttemptFailure 与 AttemptInterrupted](#failure-evidence) | 把 SDK 事实翻译成统一对象，向上携带调用编号和脱敏原因 |
| 4 | [ExecutionJournal.record_failure](#failure-transaction) | 运行 `FailureTests`，检查延迟重排、未知暂停、永久阻塞与事务回滚 |
| 5 | [RecoveryManager.decide](#decisions) | 用已有凭据区分执行、采纳、暂停、重试和阻塞，先跑 `PolicyTests` 的决策用例 |
| 6 | [RetryPolicy.next_retry_at](#retry-clock) | 第 4 步已调用此方法。验证默认延迟、整秒取整和次数用尽的行为 |
| 7 | [队列与 Worker 接线](#retry-queue) | 到期重领、再次登记、[采纳旧回执](#adoption)，对照 `run_once` 复测。未知结果不重发 |

## 先看一张工单

假设 AG-17 要修复磁盘告警，步骤叫 `execute-1`，最多尝试 3 次。下面演示完成练习后的行为。

| 时间 | 发生的事 | 步骤 epoch | 新增尝试 | 此时还可以尝试几次 |
| --- | --- | ---: | --- | ---: |
| 09:00:00 | A 领取，写入调用意图 | 1 | 第 1 次，i-1 | 2 |
| 09:00:01 | A 确认业务请求没发出，记录暂时失败，安排 5 秒后重试 | 1 | 无 | 2 |
| 09:00:06 | B 领取，尚未调用 `begin` 就断电 | 2 | 无 | 2 |
| 09:00:36 | C 接管，核实上次安全失败，登记并运行 | 3 | 第 2 次，i-2 | 1 |
| 09:00:40 | C 已完成 `complete`，在 `finish` 前崩溃 | 3 | 无 | 1 |
| 09:01:06 | D 接管，核对成功回执和真实候选，补交结果 | 4 | 无 | 1，步骤已结束 |

假设每次租期 30 秒，B、C 崩溃前均未续租。最终 `workflow_steps` 的 `execute-1` 仍为一行，状态为 `SUCCEEDED`，`epoch=4`。它对应的 `workflow_agent_turns` 只有两行。

| attempt_no | epoch | worker_id | invocation_id | status | error_code | retryable | turn_id | adopted_epoch |
| ---: | ---: | --- | --- | --- | --- | ---: | --- | ---: |
| 1 | 1 | A | i-1 | FAILED | BEFORE_INPUT | 1 | NULL | NULL |
| 2 | 3 | C | i-2 | COMPLETED | NULL | 0 | t-2 | 4 |

D 没有运行 Agent。第 2 次尝试的发起者仍是 C。D 提交成功后才创建 `verify-1`，验收失败后创建的 `execute-2` 有独立的技术尝试上限。

### 每个编号解决一个问题

| 字段 | 什么时候产生 | 用来回答什么 |
| --- | --- | --- |
| `run_id / step_id` | 工单或步骤入队 | 这几次尝试是不是同一个工作项 |
| `workflow_runs.session_id` | 提交工单 | Workflow 自己的逻辑会话是什么 |
| `epoch` | 每次成功领取递增 | 现在谁有执行权，能不能拒绝旧 Worker |
| `attempt_no` | `begin` 的事务成功提交 | 这个步骤登记了第几次业务执行，包含首次 |
| `invocation_id` | 发送输入前分配，全程不改 | SDK 没返回轮次时，拿什么关联这次调用和失败 |
| `sdk_session_id / external_session_id` | SDK 先给句柄，首次成功后才绑定到工单 | 中断后查哪个对话，后续复用哪个对话 |
| `turn_id / external_turn` | SDK 成功后 | 自研使用真实轮次号。DeepSeek 使用本地追踪号及可选的会话内数字序号 |

一次 `session.run(prompt)` 内即使调用模型 10 次、工具 5 次，仍属一次业务尝试。DeepSeek 的权限在初始化会话时生效，不额外产生一次业务输入。当前边界是**成功提交 STARTED**。创建或恢复 SDK 会话在它之前，失败时没有调用编号，走步骤级暂停和脱敏诊断，不占用本练习的尝试次数。若要统计 SDK 启动故障，可另记运行日志。

<a id="latest"></a>

## 手写第一步 · ExecutionJournal.latest()

**先解决“上次登记的那一行是什么”。** `latest(run_id, step_id)` 的返回类型是 `AgentAttempt | None`。只读 [workflow_agent_turns](../sql/schema.sql)，保留原始执行事实。决定重试、创建 SDK 会话和修改任务状态都在后面。现在只需打开 [turn_store.py](../src/agent_workflow/workflow/turn_store.py) 和 [LatestTests](../tests/workflow/journal_lab.py)。

### 先用数据推一次

下面是单独构造的查询样例，省略日期并把两条记录放在同一秒，专门检验排序。它不模拟上文 5 秒的退避过程。先预测 `latest(17, "execute-1")` 会选哪一行。

| run_id | step_id | attempt_no | epoch | started_at | status | 是否返回 |
| ---: | --- | ---: | ---: | --- | --- | --- |
| 17 | execute-1 | 1 | 1 | 09:00:03 | FAILED | 序号较小 |
| 17 | execute-1 | 2 | 3 | 09:00:03 | STARTED | **返回这一行** |
| 17 | execute-2 | 1 | 1 | 09:01:00 | COMPLETED | 步骤不同 |
| 18 | execute-1 | 1 | 1 | 09:02:00 | COMPLETED | 工单不同 |

第 2 代只核查，没有登记请求。即便当前 Worker 已持有第 4 代租约，也要读出第 3 代留下的第 2 次尝试。若只找已完成的行，最需要核实的 `STARTED` 就被漏掉了。若再查 `latest(17, "execute-3")`，本例才应返回 `None`。

```mermaid
flowchart TD
    A["收到 run_id 和 step_id"] --> B["用父类只读事务查询尝试表"]
    B --> C["按工单和步骤过滤，按尝试序号从大到小取一条"]
    C --> D{"查询结果"}
    D -->|没有匹配行| E["返回 None"]
    D -->|查询异常| F["向上传播异常，禁止据此重发"]
    D -->|有记录| G["按列名取值，转换时间、枚举、布尔值"]
    G -->|成功| H["按字段名构造 AgentAttempt 快照"]
    G -->|数据不符合约定| F
```

### 写方法时分五步

1. **取得只读连接。** `ExecutionJournal` 继承 [SQLiteTaskStore](../src/agent_workflow/workflow/sqlite_tasks.py)。先读父类的 `_transaction`。默认 `write=False`，上下文管理器负责连接、事务及退出清理，且已经设置 `sqlite3.Row`。方法里无需重复打开数据库、建表或主动提交。
2. **确定查询范围。** 两个占位符分别绑定 `run_id` 和 `step_id`，把参数作为独立值传给 `execute`。查询需要组成对象的完整一行。无需关联 `workflow_runs` 或 `workflow_steps`，也不要用当前配置、当前租约代次、非空 `turn_id` 或某一种状态过滤旧日志。
3. **让 SQLite 选出最新行。** 按 `attempt_no` 降序，只保留一行，再用游标的 `fetchone()` 取回。表中 `(run_id, step_id, attempt_no)` 唯一，固定前两列后，序号足以确定顺序。仅取最大序号无法得到其余凭据。时间可能相同，`epoch` 记录的是领取次数。
4. **分别处理空行和空字段。** 未命中时 `fetchone()` 返回 `None`，提前结束。命中时，`turn_id`、`completed_at`、`error_code` 都可能为空，仍需返回完整对象。数据库打不开、查询出错或类型转换失败应保留异常，不能把“读不到”解释成“没有执行过”。
5. **按列名构造对象。** 参考 [sqlite_tasks.py 的 _step](../src/agent_workflow/workflow/sqlite_tasks.py) 先整理字段字典，再构造 [AgentAttempt](../src/agent_workflow/workflow/entities.py)。`kw_only=True` 要求按字段名传参，`frozen=True` 要求在构造前完成转换。表列顺序与数据类声明顺序不同。类型注解本身不会把数据库字符串转换成枚举。

### 哪些字段需要转换

| SQLite 读到的值 | Python 目标 | 容易忽略的地方 |
| --- | --- | --- |
| `started_at`、`completed_at` 的东八区日期文本 | Unix 毫秒整数 | 复用同包 `sqlite_tasks._fields`，它已经调用 [unix_ms](../src/agent_workflow/db_time.py)。空值保留为 `None`，不要重复换算 |
| `status` 的 `"STARTED"` 等文本 | `AttemptStatus` 对应成员 | 与任务的 `WorkflowState` 和步骤的 `StepStatus` 分开 |
| `error_code` 的 `"SDK_REJECTED"` 或 `NULL` | `AttemptErrorCode.SDK_REJECTED` 或 `None` | 只有非空时才转换。未知枚举值应暴露数据问题 |
| `retryable` 的整数 0 或 1 | 布尔值 `False` 或 `True` | `1 == True` 成立，但单测用 `assertIs` 检查对象身份 |
| `invocation_id`、`attempt_no`、`epoch`、`turn_id` 等其他列 | 依照原记录保留 | 不生成新编号，不重算预算，也不根据错误文案修正状态 |

两个枚举都在 `entities.py`。`_fields` 是模块级函数，`_transaction` 是继承来的实例方法。公共方法 `latest` 打开只读事务，私有方法 `_latest(db, run_id, step_id)` 复用传入的连接。`begin` 在写锁内调用 `_latest`，用同一连接完成查询和登记。

### 在 PyCharm 调试两条用例

在 `agent-workflow/` 下分别运行。使用项目虚拟环境，两个用例都只需要临时 SQLite。

```sh
../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests.test_empty_then_started_then_completed -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests.test_same_second_reads_latest_attempt_and_decodes_types -v
```

- **第一条用例会进入四次 `latest`。** 在取行之后和返回之前设断点。前两次分别查另一张工单和不存在的步骤，均应为空。第三次得到 `STARTED`，开始时间为 3000 毫秒。第四次得到 `COMPLETED`，完成时间为 4000 毫秒、回答长度为 2、`turn_id` 为 `sdk-turn`。两次快照的 `invocation_id` 相同，旧快照仍是 `STARTED`。
- **第二条用例在同一秒写入两次尝试。** 它独立构造失败数据，预期读到 `invocation_id=second`、`attempt_no=2`、`epoch=3`，并得到错误枚举 `SDK_REJECTED` 与真正的布尔值 `True`。如果日志行选对但测试仍失败，先在调试器里查看字段的实际类型。
- **并发与异常**　[LatestReadTests](../tests/workflow/test_execution_journal.py) 用两个连接验证读写隔离。写事务尚未提交时，`latest` 读到已提交的 `STARTED`，提交后再读才得到 `UNKNOWN`。遇到无法识别的错误码时，枚举转换会抛出异常，避免将损坏的记录误判为从未执行。

<a id="retry-layers"></a>

## 重试发生在哪一层

**程序根据执行证据、错误分类和预算决定重试，无需再调用模型。** 模型能帮助解释测试失败或生成修复方案。要判断某个 PR 是否已创建，应该用操作记录和仓库查询结果核实。租约只能约束谁能回写工作流库，无法撤销已经发出去的请求。

```mermaid
flowchart TD
    subgraph W["Workflow · 一次业务尝试"]
        A["Worker 领取 EXECUTE"] --> B["ExecutionJournal.begin 登记一次"]
        B --> C["适配器调用 session.run"]
        J["核对执行回执和候选"] --> K["停止心跳后持最新票据提交"]
    end
    subgraph H["Harness · 同一轮对话"]
        D["发起一次模型请求"] --> E{"本次请求结果"}
        E -->|满足模型请求重试策略| R["记录重试并等待"]
        R --> D
        E -->|提出工具调用| F["检查工具权限"]
        E -->|结束或失败| I["返回结果或异常"]
        G["追加工具结果"] --> D
    end
    subgraph T["Tool · 一次外部操作"]
        V["按稳定业务操作号查重"] --> X["复用已有结果或执行并留凭据"]
    end
    C --> D
    F --> V
    X --> G
    I --> J
```

图中工具查重是写操作的设计目标。当前 DeepSeek 配置默认只读，允许为隔离工作区单独配置写权限。将来执行写操作时，每层需要回答不同的问题。

| 层级 | 请求失败后先查什么 | 能重做的最小单元 |
| --- | --- | --- |
| Harness | 当前模型请求的失败码、已尝试次数、提供方建议的等待时间 | 仍在进行的 Turn 中失败的模型请求 |
| Workflow | 旧调用是否终止、日志、会话、可信产物、执行权和预算 | 证据表明确实需要且可以重做的业务步骤 |
| Tool | 外部系统是否已接受或完成操作，是否支持按同一业务键去重 | 可安全重放的那一项操作 |

例如创建草稿 PR 时，先持久化绑定仓库、分支、候选版本和操作类型的操作号，再发请求。响应丢失时，核对已有 PR。`invocation_id` 每次业务尝试都会变化，不能单独充当跨尝试的去重键。旧 Worker 可能还在执行，换了 `epoch` 或切换 Harness 也不能证明旧写入没有发生。

### DeepSeek Harness、Codex 和 LangGraph 分别重试什么

| 对照对象 | 已核实的机制 | 对本项目的启发 |
| --- | --- | --- |
| [DeepSeek Harness 0.3.0-rc.2](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/llm/llm-retry/README.md) | 提供方定义策略，`dsh-llm-retry` 在 Agent Loop 中处理失败的模型请求，等待前持久化记录 | 同一业务尝试可以有多次 HTTP 请求。内部重试不增加 `attempt_no` |
| [Codex 配置参考](https://learn.chatgpt.com/docs/config-file/config-reference) | `request_max_retries` 控制提供方 HTTP 请求重试，默认 4。`stream_max_retries` 控制 SSE 流中断重试，默认 5 | 分开识别请求失败与流中断。这两个上限都不能作为整张工单的重试授权 |
| [LangGraph 容错与幂等](https://docs.langchain.com/oss/python/langgraph/fault-tolerance) | 节点可用 `RetryPolicy.retry_on` 指定异常或判定函数。重试从节点入口重新执行，检查点无法撤销已发送的外部写入 | 将外部操作做成可核验、可去重的小步骤，避免重跑整段有副作用的逻辑 |

[项目依赖](../pyproject.toml)锁定 `deepseek-harness-sdk==0.3.0rc2`。阅读源码可从 [Python SDK 的 Session.run 和 resume_session](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/python/sdk/src/deepseek_harness/api.py) 进入，再读[重试插件说明与源码导航](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/llm/llm-retry/README.md#understand-the-implementation)。恢复会话只加载持久历史。随后再次调用 `session.run(prompt)` 会提交一条输入，不能用它来查询上一次是否成功。

若想跟读当前主分支的 TypeScript 源码，可依次打开[错误分类](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm/src/error.ts)、[提供方重试策略](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm/src/retry-policy.ts)和[重试插件入口](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-retry/src/index.ts)。主分支可能有新变化，以下说明与回放对应项目锁定版本。

### DeepSeek 内部如何判断

在已加载重试插件、使用默认普通模式时，首次请求之后最多额外重试 5 次。默认允许的错误分三组。

| 类型 | 错误码 | 示例 |
| --- | --- | --- |
| 响应内容 | `EMPTY_RESPONSE`、`INVALID_TOOL_ARGUMENTS` | 响应为空，或工具参数无效且尚未调用该工具 |
| 服务端 | `RATE_LIMIT`、`SERVER` | 限流、服务暂时不可用 |
| 通信 | `TIMEOUT`、`TRANSPORT` | 当前模型请求超时或传输失败 |

```mermaid
flowchart TD
    A["同一 Turn 内发起模型请求"] --> B{"请求成功？"}
    B -->|是| C{"有工具调用？"}
    C -->|有| D["按权限执行工具，追加结果"]
    D --> A
    C -->|无| E["返回最终结果"]
    B -->|否| F["适配器提供结构化错误码"]
    F --> G{"普通模式允许且未耗尽预算？"}
    G -->|否| J["交给后续恢复处理或结束本轮"]
    G -->|是| K["确定等待时间，写入 llm/retry"]
    K --> L{"等待是否正常结束？"}
    L -->|是| M["写入 llm/retry-started"]
    M --> A
    L -->|取消| N["停止本次重试"]
```

本地指数退避从 500 毫秒开始，最大 10 秒，叠加约 ±10% 随机抖动。提供方的 `Retry-After` 合法且在策略范围内时优先采用。这个版本还支持 `always` 模式，此处仅讨论普通模式。三个回放用例没有测量最大次数或等待上限，参数取自[对应版本的官方策略说明](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/llm/llm-retry/README.md#use-this-package)。

若外层也对同一个失败盲目执行 3 次，且每次只有这一个模型步骤、每步都用尽 5 次额外重试，就可能发出 `3 × (1 + 5) = 18` 次请求。这只是说明多层重试会放大请求数。一轮还可能执行多个工具和模型步骤。

<a id="harness-replay"></a>

## 故障回放 · 两次 HTTP 请求为什么只记一条尝试

**实验范围**　使用真实的 `DeepSeekHarnessExecutor`、官方 SDK 和子进程，模型端由本机 HTTP 服务模拟。每组独立创建临时库，用 `SQLiteWorkerStore` 领取 `execute-1`，只调用一次适配器的 `execute`。观察业务输入的 `result.events` 以及 `workflow_agent_turns`。实验在适配器返回或抛错时结束，没有调用 Worker 的 `finish`，也没有提交真实 Git 改动。

| 模拟的 `/v1/messages` 响应序列 | 首次错误码 | 业务输入 `finish_reason` | 日志行数 | `attempt_no / epoch` | `status / external_turn` |
| --- | --- | --- | ---: | --- | --- |
| 503 → 200 | SERVER | completed | 1 | 1 / 1 | COMPLETED / 1 |
| 429 → 200 | RATE_LIMIT | completed | 1 | 1 / 1 | COMPLETED / 1 |
| 401，未再请求 | AUTH | error | 1 | 1 / 1 | STARTED / NULL |

以下只列出与重试有关的事件，省略其他通知和错误原文。

```text
503 和 429
turn/start → assistant/attempt → llm/retry → llm/retry-started
           → assistant/message → turn/end (completed)

401
turn/start → assistant/attempt → turn/end (error, AUTH, 401)
```

**先区分两个 401。** [领取前健康检查](workflow-harness.md#health)的 `GET /models` 若返回 401，`ensure_ready` 会抛出 `ExecutorUnavailableError`，本轮跳过 `claim`，不新增尝试，步骤状态保持不变。上表统计的是业务推理请求，复盘时直接调用执行器，或让模型列表返回 200 后仅对推理请求注入错误。两种 HTTP 请求分开计数。

[WorkerOutcome](workflow-worker.md#outcomes) 记录调度结果。领取后已登记的业务请求返回 401 时，[适配器](../src/agent_workflow/adapters/deepseek.py)从最后一次 `turn/end` 中提取允许公开的错误码和状态码，若完整事件证明首步拒绝则返回 `BLOCKED`，缺少证明时返回 `PAUSED`。可运行[终态脱敏测试](../tests/workflow/test_harness.py)复现。探测的 `retryable` 只适用于再次探测服务，不能代替业务尝试的重试判定。

**为什么直接调用适配器和运行完整 Worker 看到的状态不同？** 单独调用适配器时，`begin` 已经提交，抛出 `AttemptInterrupted` 后还没有人提交失败，所以此时仍能读到 `STARTED`。完整 Worker 在停止心跳后用最终票据更新同一行。若只能确认 HTTP 401、无法排除本轮已执行过工具，则尝试为 `UNKNOWN`，步骤为 `FAILED`，工单保持 `EXECUTING`，调度返回 `PAUSED`。失租时不能补写失败。

复现时可参考 [runtime_lab.py](../tests/workflow/runtime_lab.py) 的隔离环境、`LocalMessages` 和临时目录。该文件现有测试只覆盖正常回放及会话恢复。上表来自另外进行的三次临时故障注入，直接运行原用例不会得到这三个错误。按以下顺序复盘即可。

1. 使用临时 HOME、临时工作区、测试密钥和仅指向 `127.0.0.1` 的模型端点。每组重新创建会话、任务库和请求计数器。
2. 本机服务第一次接到业务请求时返回对应 HTTP 状态以及模拟错误类型 `overloaded_error`、`rate_limit_error` 或 `authentication_error`。若再次收到请求，返回夹具中正常的 SSE 回答。
3. 在 `result = session.run(prompt)` 下一行、抛出 `AttemptInterrupted` 之前查看业务事件。对比请求数、`turn/end` 终态和文末查询结果。不要把模型列表探测计入业务推理次数。
4. `COMPLETED` 表示已确认有效 SDK 回执。没有受控 Git 候选时，完整 Worker 仍可能把任务置为 `BLOCKED`。若进程中断连 `RunResult` 都没有拿到，需要独立核实外部结果。

## Worker 怎样串起来

下图对应当前执行路径。先读 [DefaultWorkflowRunner.run_once](../src/agent_workflow/workflow/worker.py)，再对照每个事务的位置。所有 SDK、Git 和文件检查都在写事务之外。

```mermaid
flowchart TD
    Q["next_step 找到候选步骤"] --> Ready{"执行器健康或已关闭自动检查？"}
    Ready -->|否| Preflight["抛出 ExecutorUnavailableError，不新增尝试"]
    Ready -->|是| L{"claim 成功且快照匹配？"}
    L -->|否| X["退出本轮"]
    L -->|是| H["启动心跳，查询最新尝试，旧成功先只读核验产物"]
    H --> D{"RecoveryManager.decide"}
    D -->|EXECUTE 或 RETRY| SDK["按配置初始化权限，创建或恢复 SDK 会话"]
    SDK -->|取得句柄| B["短事务 begin 复查并登记 STARTED"]
    SDK -->|尚未登记就中断| P
    B -->|执行权失效或重复| Guard["停止心跳，不重发"]
    B -->|提交成功| Input{"发送前租约仍有效？"}
    Input -->|否| Guard
    Input -->|是| Run["事务外提交业务输入"]
    Run -->|可信成功| G["独立核实本步候选"]
    G --> C["complete 保存回执、会话和可用的产物引用"]
    Run -->|失败或结果不明| F["携带调用编号和脱敏失败证据"]
    D -->|RESTORE| R["读取已核实的旧结果和候选"]
    D -->|PAUSE 或 BLOCK| P["构造暂停或受阻结果"]
    C --> Stop["停止心跳，等待线程退出"]
    F --> Stop
    R --> Stop
    P --> Stop
    Stop -->|续租异常| FailLease["抛出 LeaseRenewalError，禁止提交"]
    Stop -->|正常退出| Valid{"还有最新有效票据？"}
    Valid -->|否| Lost["LEASE_LOST"]
    Valid -->|是| Route{"本轮需要提交什么？"}
    Route -->|新失败| Fail["record_failure_outcome 原子记录和分流"]
    Route -->|恢复旧成功| Adopt["adopt 复核新票据和旧回执"]
    Adopt -->|采纳成功| Finish["finish 复核并提交"]
    Adopt -->|拒绝| Lost
    Route -->|正常结果或暂停| Finish
    Fail -->|成功| Status["RETRY_SCHEDULED、PAUSED 或 BLOCKED"]
    Fail -->|拒绝| Lost
    Status --> X
    Finish --> X
    Guard --> X
```

`heartbeat.stop()` 等线程退出并返回最后一张票据，**不会额外再续租一次**。从停止心跳到数据库拿到写锁仍有时间差。新方法在取得锁后读取 `clock()`，核对数据库里的最新票据。命令行 Worker 给 SQLite 仓储注入时钟，`finish` 也在取得写锁后再次取时，避免锁等待跨过截止点。

<a id="failure-evidence"></a>

## 一次失败只提交一次

### 从 DeepSeek 事件提取什么

1. **先关联本次调用。** 以业务 `session.run(prompt)` 的结果为准，核对 `session_id`，将失败关联到 `begin` 分配的 `invocation_id`。权限配置不占业务轮次。若尚未登记、失租或后置 Git 读取出错，不能伪造一次新的 SDK 失败。
2. **先看结局，再看过程。** 结合 `result.finish_reason` 与该输入的根会话 `turn/end`。这次 429 回放中，`llm/retry.data.failure.code` 为 `RATE_LIMIT`，最终 `turn/end.data.reason.kind` 为 `completed`。若把首次失败当成最终失败，就会错误地重发已成功的任务。
3. **保留结构化分类。** 401 回放中，`turn/end` 的 `data.reason.kind` 为 `error`，`data.reason.error.code` 为 `AUTH`，`data.reason.error.status` 为 401。这些字段来自本次回放，其他故障可能缺少其中一项。缺少终态、会话错配或传输中断时，不从异常文案猜测外部动作是否完成。
4. **映射到统一对象。** 本例第一次模型请求被拒绝，确认没有先前工具写入后，可以映射为 `FAILED`、`AttemptErrorCode.SDK_REJECTED`、`retryable=False`，展示“模型服务拒绝认证，请检查凭据”。`AUTH` 属于提供方代码，直接写入当前 `error_code` 会导致后续枚举转换失败。若后续需要跨供应商排查，可单独增加可选的 `provider_error_code`、`http_status`。当前实体和 SQL 没有这两列。
5. **分清错误层级。** 模型请求遇到 429、503 时，先由 Harness 按内部策略处理。若最终仍失败，Workflow 还要核实整个 Turn 中此前是否执行过写工具。`TimeoutError` 或 HTTP 状态码本身不足以授权重发整轮。

### 适配器负责区分事实

在 [自研适配器](../src/agent_workflow/workflow/executor.py) 和 [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 的 `begin`、`session.run(prompt)`、`complete` 前后设断点。两条路径都可观察 `check_before_input` 拦截失租的情况。

| 故障位置 | 建议状态和原因 | 允许自动重发 |
| --- | --- | --- |
| 取得调用编号后，能证明业务输入未发出，且故障是暂时的 | FAILED / BEFORE_INPUT | 可申请 |
| 权限被明确拒绝，需要修复配置 | FAILED / PERMISSION_DENIED | 否 |
| SDK 明确拒绝且确认没有产生副作用 | FAILED / SDK_REJECTED | 配置错误须修正后人工确认 |
| 发出后超时或连接断开 | UNKNOWN / TIMEOUT 或 DISCONNECTED | 否 |
| SDK 返回其他会话或未给出可信结果 | UNKNOWN / INVALID_RECEIPT | 否 |
| SDK 成功后读取 Git 抛错 | 租约有效时仍记录 COMPLETED，引用留空，保留异常 | 否 |
| 进程直接退出，来不及捕获异常 | 保持 STARTED，交给新持有人核对 | 否 |

[AttemptInterrupted](../src/agent_workflow/workflow/runner.py) 携带 `invocation_id` 和 `AttemptFailure`。异常和日志共用 `AttemptFailure.validate()`，当前只有 `FAILED` 且分类为 `BEFORE_INPUT` 或 `SDK_REJECTED` 才允许标记 `retryable=True`。适配器仍须确认故障是暂时的、能够安全重做，并提供不超过 500 字的脱敏短句。校验长度不能替代脱敏。`ExecutionConflict`、失租、登记前异常及已确认成功后的错误单独处理。

**Worker 只提交一次失败。** `run_once` 捕获 `ExecutionInterrupted` 后先记录一次[本地异常堆栈](workflow-worker.md#traceback)，再区分带调用编号的 `AttemptInterrupted` 和普通中断。堆栈不写进步骤、尝试表或时间线。在 `finally` 中停止心跳，拿到最新票据后，带调用编号的失败只走 `record_failure_outcome`。原有 `record_failure` 是同一事务的布尔入口。直接返回事务内计算的枚举，避免提交后重新查询时读到另一个 Worker 的更新。

| 事实 | 写入步骤 | 调度结果 |
| --- | --- | --- |
| 已确认安全失败且还有次数 | `PENDING`，设置 `next_retry_at` | `RETRY_SCHEDULED` |
| 发送后结果未知 | `FAILED`，写 `STEP_PAUSED` | `PAUSED` |
| 永久失败或达到上限 | `FAILED`，工单转为 `BLOCKED` | `BLOCKED` |
| 票据失效或本次登记已被处理 | 不写入 | `LEASE_LOST` |

两个内置适配器没有根据超时、HTTP 状态码或模型回答自动生成可重试凭据。可重试场景由[队列测试](../tests/workflow/test_worker_recovery.py)提供明确的 `BEFORE_INPUT` 证据，生产适配器也必须能证明业务输入没有生效。调度器不会在异常处理中直接重发。

<a id="failure-transaction"></a>

### 一笔短事务内同时落四处

可以从 [FailureTests](../tests/workflow/journal_lab.py) 直接进入 [record_failure](../src/agent_workflow/workflow/turn_store.py)。假设同一个 `execute-1` 的 `max_attempts=3`，工单的 `retries_left=0`。第一次调用在输入发出前遇到暂时故障，且确认可以安全重做。提交后可观察到四处变化。

| 表 | 本次提交的结果 |
| --- | --- |
| `workflow_agent_turns` | `begin` 登记的第 1 行由 `STARTED` 改为 `FAILED`，保留调用编号，记录错误、`retryable=1` 和完成时间 |
| `workflow_steps` | 同一个 `execute-1` 从 `RUNNING` 回到 `PENDING`，释放租约，保存错误和 `next_retry_at` |
| `workflow_runs` | 工单保持 `EXECUTING`，版本加 1，`retries_left` 仍为 0 |
| `workflow_outbox` | 新增一条 `STEP_RETRY_SCHEDULED`，版本与工单一致 |

`record_failure` 负责安排下次可领取的时间。[到期重领](#retry-queue)只增加 `epoch`。第 2 条尝试要等持票者复核后调用 `begin` 才能创建。

```mermaid
flowchart TD
    Start["record_failure 校验失败事实"] --> Lock["BEGIN IMMEDIATE 后读取时钟"]
    Lock --> Check{"票据有效且本次仍为 STARTED？"}
    Check -->|否| No["返回 False，保持数据库不变"]
    Check -->|是| Row["更新原尝试，记录原因和完成时间"]
    Row --> Kind{"已确认失败且安全重做？"}
    Kind -->|结果未知| Pause["步骤 FAILED，任务保持 EXECUTING，STEP_PAUSED"]
    Kind -->|不可重试| Block["步骤 FAILED，任务 BLOCKED，EXECUTION_BLOCKED"]
    Kind -->|是| Budget{"尝试序号小于上限？"}
    Budget -->|否| Block
    Budget -->|是| Wait["步骤 PENDING，设置 next_retry_at，STEP_RETRY_SCHEDULED"]
    Pause --> Write["释放租约，更新步骤和任务版本，追加一条 outbox"]
    Block --> Write
    Wait --> Write
    Write --> Commit{"全部写入成功？"}
    Commit -->|是| OK["提交并返回 True"]
    Commit -->|否| Undo["回滚整笔事务并抛出异常"]
```

1. 入口拒绝伪造的成功状态、空原因、过长文案和 `UNKNOWN + retryable=True`。进入写事务后核实 `run_id / step_id / harness_profile / run_version / owner / epoch`、步骤和任务状态、截止整秒和毫秒尾数，要求 `now < lease_until`。
2. 按同一代次和 `invocation_id` 更新本次 `STARTED`。行数不是 1 就停止，确保迟到回执、重复提交不能动其他尝试。`retryable` 表示这次失败是否可安全重做，预算单独检查。
3. 更新原步骤的 `error`，清空 `owner / lease_until`，`lease_fraction` 复位为 `000`。只有安排重试的 `PENDING` 才有 `next_retry_at`。工单的 `retries_left` 专用于验收失败后的修复。
4. 更新 `workflow_runs.version` 并追加一条 `workflow_outbox`，事件版本与提交后的工单一致。需要进入 `BLOCKED` 时沿用 [transition](../src/agent_workflow/workflow/state.py)。任意一步异常都让事务回滚。已经修改过表时不要直接 `return False` 导致部分提交。

`STEP_PAUSED` 是时间线事件。当前没有单独的工单暂停枚举，步骤为 `FAILED`，任务保持 `EXECUTING`，不会被普通轮询再次领取。仅当旧会话能独立证实首次请求遭拒时，可以通过[手动重试入口](#manual-retry)复核版本并留存核验事件。其他未知结果继续暂停。

<a id="decisions"></a>

### 接管后判断能否重做

**为什么 `record_failure` 已经判断过，还要调用 `decide`？** 两个方法可能由不同的 Worker 执行。旧 Worker 只有拿到失败证据且仍持有效租约时才能提交失败。新 Worker 接管的步骤也可能从未调用过 Agent，或者 Agent 已经成功。

| 时机 | 要解决的问题 | 对数据库的影响 |
| --- | --- | --- |
| A 提交 `record_failure` | 本次失败应该暂停、阻塞，还是安排何时重试？ | 写本次失败、释放租约、更新步骤和工单、追加事件 |
| B 领取后读取 `latest`，调用 [decide](../src/agent_workflow/workflow/recovery.py) | 按最新记录和当前上限，接下来允许做什么？ | 只返回 `RecoveryAction`，不新增尝试、不重新计时 |

举例，A 在 `begin` 后发送请求，Agent 已经改完文件，但 A 在收到回执前断电。此时没有执行 `record_failure`，库中只留下 `STARTED`。即使 `attempt_no=1`、`max_attempts=3`，B 也必须先暂停。若 A 在 `complete` 后、`finish` 前退出，B 读到的是 `COMPLETED`，可以在核实产物后补交已有结果。

只有 `FAILED` 分支需要复核重试资格。失败入库和接管共用 `RetryPolicy.has_attempts_left` 比较次数。接管时直接使用已保存的 `retryable`，不再解析 SDK 异常。例如第 1 次失败时上限为 3，A 已安排重试。如果之后上限调整为 1，B 以当前上限为准，返回 `BLOCK`。在上限不变的普通重试中，两次判断应当一致。

| 最近一条记录 | 补充条件 | 动作 | 再发业务请求 |
| --- | --- | --- | --- |
| 无 | 确认该版本所有输入都先登记、没有遗留外部动作 | EXECUTE | 允许 |
| STARTED | 断电后没有可信终态 | PAUSE | 禁止 |
| UNKNOWN | 超时、断连、回执错配 | PAUSE | 禁止 |
| COMPLETED | 同会话、同任务和步骤，有可复核的结果引用和候选 | RESTORE | 禁止 |
| COMPLETED | 缺少证明，或只有模型声称提交成功 | PAUSE | 禁止 |
| FAILED | 安全重试且次数未满 | RETRY | 通过到期领取和登记检查后允许 |
| FAILED | 永久失败或预算耗尽 | BLOCK | 禁止 |

若日志缺失、读取失败或配置不一致，先暂停核查。只有确知该版本遵守先登记再调用，才可把“没找到”传给决策器作为首次执行。次数用完仍可采纳成功结果，先检查是否已完成。

```mermaid
flowchart TD
    A["已取得执行权，检查上次尝试"] --> B{"日志是否完整可读？"}
    B -->|否| P["PAUSE · 等待核实"]
    B -->|是| C{"最近一次登记"}
    C -->|无记录且确认调用前必登记| E["EXECUTE · 首次执行"]
    C -->|无记录但无法确认有无遗留操作| P
    C -->|STARTED 或 UNKNOWN| P
    C -->|COMPLETED| D{"会话、回执和产物可信？"}
    D -->|是| R["RESTORE · 只补交结果"]
    D -->|否| P
    C -->|FAILED| T{"已记录 retryable 为真？"}
    T -->|否| K["BLOCK · 需要修复或人工处理"]
    T -->|是| M{"attempt_no 小于当前 max_attempts？"}
    M -->|否| K
    M -->|是| W["RETRY · 调用前由 begin 在写事务中复核"]
```

从 [RecoveryManagerTests](../tests/workflow/test_recovery.py) 调试上述场景。`evidence_verified=True` 表示调用方已经独立核实会话、回执和真实产物，只对 `COMPLETED` 有效。若记录缺少 `sdk_session_id`、`turn_id` 或 `result_ref`，仍然返回 `PAUSE`。`complete` 在有可信候选时保存 `result_ref`，恢复时再次读取该步骤的真实产物并核对引用。

例如 Agent 已创建草稿 PR，返回途中连接超时。超时可能是暂时的，外部 PR 却可能已存在。先用稳定操作号核对远端。查到匹配项就复用，查询本身失败则继续保持未知。代码测试未通过属于验收修复流程，消耗的是 `retries_left`。

<a id="retry-clock"></a>

### 对安全失败设置等待时间

`RetryPolicy.next_retry_at` 接收刚失败的序号、当前毫秒数和总上限。默认 `max_attempts=3` 含首次，所以至多再发两次。第 1 次失败等待 5 秒，第 2 次等待 30 秒，第 3 次失败返回 `None`。若提高上限，沿用最后一档延迟。默认值是练习参数，可按 SDK 的限制再调。

举例，`now=4001`，等待 5000 毫秒，目标是 9001。`db_time` 会舍掉不足一秒的部分，直接保存会在 9000 提前重试。因此先向上取整到 10000 再转为文本。若目标本来就是 9000，保持 9000。`next_retry_at` 持久化，进程重启后等待仍然有效，Worker 无需占用线程睡眠。

<a id="retry-queue"></a>

## 让重试重新排队

从 [RetryClaimTests](../tests/workflow/test_retry_claim.py) 进入 [SQLiteWorkerStore](../src/agent_workflow/workflow/sqlite_worker.py)。A 在 4 000 毫秒记录一次安全失败，等待 5 秒。假设 B 在到期时尝试领取同一个 `execute-1`。

| 时间（毫秒） | 操作 | 步骤状态 | next_retry_at | epoch | attempt_no |
| ---: | --- | --- | --- | ---: | ---: |
| 4 000 | A 提交失败并释放租约 | PENDING | 9 000 | 1 | 1 |
| 8 999 | 查询或直接按主键领取，均返回 `None` | PENDING | 9 000 | 1 | 1 |
| 9 000 | B 调用 `next_step`，只读到候选 | PENDING | 9 000 | 1 | 1 |
| 9 000 | B 调用 `claim`，提交新租约 | RUNNING | NULL | 2 | 1 |
| 9 001 | B 调用 `begin`，新增 `STARTED` | RUNNING | NULL | 2 | 2 |
| 9 002 | B 用同一代票据重复登记，抛出 `ExecutionConflict` | RUNNING | NULL | 2 | 2 |

1. `next_step` 和 `claim` 共用 `_find_candidate`。普通 `PENDING` 没有等待时间，技术重试必须满足 `next_retry_at <= 当前整秒`。先过滤再排序，避免等待中的队首挡住其他工单。
2. `claim` 取得写锁后在同一连接复查。若 B、C 都看到候选，先提交者将步骤改为 `RUNNING`，同时清空 `next_retry_at`。另一方会看到尚未过期的新租约，返回 `None`。这次领取记录 `STEP_CLAIMED`，工单保持 `EXECUTING`，版本加一。写事件失败时租约、等待时间和版本一起回滚。

<a id="retry-begin"></a>

### begin 如何分配尝试序号

在 [BeginRetryTests](../tests/workflow/test_execution_journal.py) 的 `test_skipped_epoch_does_not_consume_an_attempt` 打断点。沿用上面的时序，假如 B 在第 9 秒领取后立刻退出，C 在第 17 秒接管，C 的 `epoch=3`。日志里只有 A 的第 1 次失败，因此 C 登记 `attempt_no=2`。同一步保留两行，调用编号各不相同。

1. [begin](../src/agent_workflow/workflow/turn_store.py) 先取得 `BEGIN IMMEDIATE` 写锁，再读取时钟。`_check` 同时核对版本、配置、会话、持有人、代次和租约，返回当前步骤的 `max_attempts`。
2. `_next_attempt_no` 在同一个事务中读取最新登记。没有记录时返回 1。有记录时要求当前 `epoch` 严格大于上次，并核对配置与已绑定的会话。首次成功前工单尚未绑定，确认安全失败后可以取得新的 SDK 句柄。
3. 复用 `RecoveryManager.decide`，只有 `RETRY` 才允许再次登记。序号是唯一正整数，因此行数应等于最大序号。若只查到 1、3 两行，历史存在缺口，先停止登记核查。
4. 通过检查后写入 `latest.attempt_no + 1`。主键 `(run_id, step_id, epoch)` 防止同代重复，唯一键 `(run_id, step_id, attempt_no)` 防止序号重复。两个连接同时登记时，后取得锁的一方会看到前者已提交的记录。若写入失败并回滚，该序号仍可使用。
5. 提交成功后才把本次 `invocation_id` 返回给适配器。`ExecutionConflict` 表示本次请求不能发送。调用 SDK 期间不持有工作流数据库写锁。

[采纳已核实的旧结果](#adoption)已接入 `_process → _recover_or_execute`。重试仍须经过普通队列，避免在异常处理里循环调用 `session.run`。

<a id="adoption"></a>

## 成功后宕机，只补交结果

```mermaid
sequenceDiagram
    participant A as Worker A
    participant J as 执行日志和步骤库
    participant S as SDK 与受控工作区
    participant B as Worker B
    A->>J: begin 登记第 1 次，epoch 为 1
    A->>S: 发送任务
    S-->>A: 返回成功轮次及可核实结果
    A->>J: complete 提交成功回执与会话绑定
    Note over A,J: A 在 finish 前退出
    B->>J: 到期后 claim，取得 epoch 2
    B->>J: latest 发现旧 COMPLETED
    B->>S: 只读核对会话、结果引用和本步骤的提交
    alt 证据匹配
        B->>J: 停止心跳后用最新票据 adopt，保留原 epoch
        B->>J: finish 再次复核，登记候选和 verify-1
    else 无法确认
        B->>J: 停止心跳后用有效票据暂停
    end
    A-->>J: 迟到的旧票据提交被拒绝
```

**按两个断点看懂 A 和 B 的分工。** 在 [恢复集成测试](../tests/workflow/test_harness.py) 的 `test_crash_after_complete_recovers_same_candidate_without_resending_prompt` 打断点，从 `run_once` 跟到 [adopt](../src/agent_workflow/workflow/turn_store.py)，再跟到 [finish](../src/agent_workflow/workflow/sqlite_worker.py)。

| 时点 | 步骤 epoch | 日志 epoch | attempt_no | adopted_epoch | 调用 SDK 的累计次数 |
| --- | ---: | ---: | ---: | --- | ---: |
| A 完成 `complete` 后退出 | 1 | 1 | 1 | NULL | 1 |
| B 到期接管，尚未核对 | 2 | 1 | 1 | NULL | 1 |
| B 核验后 `adopt` 成功 | 2 | 1 | 1 | 2 | 1 |
| B 用原 turn_id 补交 `finish` | 2 | 1 | 1 | 2 | 1 |

- 两个适配器共用 [confirm_result](../src/agent_workflow/workflow/executor.py)。业务输入成功后，受控 `CandidateReader.find` 校验工作区。`complete` 将 `finish_reason=completed` 与可信候选的 `git:<完整 SHA>` 一起提交。没有可信候选时引用为空。首次正常返回无候选会受阻，若此时宕机后接管则因缺证暂停。
- 默认命令行没有绑定真实 Git 读取器。自动恢复使用注入的读取器，要求工单、步骤、配置、已绑定 SDK 会话、轮次和提交号一致，且不能借用上一修复轮的旧提交。`adopt` 自身不访问 Git，也不会执行模型。

- 心跳运行时，在写事务外核验 SDK 会话、调用、结果及同一步骤的真实 Git 提交。已有工单的旧候选不能冒充本次产物。核查只读，不重新运行模型。官方 SDK 或只读环境无法提供证据时走暂停。
- 新持有人停止心跳后，`adopt` 核对新票据与原回执，写入 `adopted_epoch`。`finish` 只额外接收已由本代采纳的对应旧成功凭据，仍检查同一配置、绑定、轮次、候选和当前票据。若两笔事务之间再次崩溃，下一代需重新核验，不能继承上代的批准。
- 若没有 `complete` 就断电，局部事务不能保证外部工具恰好执行一次。旧进程也可能仍在运行。先核实、隔离写入或由工具端按业务操作号去重，单靠 `invocation_id` 和数据库租约无法撤销已发请求。
- `finish` 已提交但调用方没收到响应时，重新读步骤和事件。已结束的步骤不再领取，不能重复创建验收步骤。

## 离线建库、查询与调试

在 `agent-workflow/` 下执行。单元测试自动创建临时库，**做练习无需迁移开发库**。要用新代码连接已有库时，先停用该库的 API 和 Worker。旧版文本时间库执行下面的初始化命令。若仍是整数时间库，先按 [README](../README.md) 迁移时间。

```sh
../.venv/bin/python infra/init_db.py
```

旧主键无法用 `CREATE TABLE IF NOT EXISTS` 修改。[离线脚本](../infra/migrate_timestamps.py) 先在数据库同级的 `backups/` 下备份，随后在单个事务内重建、比对内容、核验外键与完整性。旧表同一步只有一条记录，即使原 `epoch=3`，也按第 1 次登记迁移。旧追踪值保留为 `invocation_id`，只有成功行保留 `turn_id`。旧版曾覆盖的原始调用号无法还原，未知 Worker 留空。升级不会重新排队或重放旧任务。

在 DBeaver 中将下面的 17 换成工单编号。即使尚未执行，左连接也能显示步骤和预算。

```sql
SELECT s.step_id, s.status AS step_status, s.epoch AS current_epoch,
       s.max_attempts, s.next_retry_at, t.attempt_no, t.epoch AS start_epoch,
       t.worker_id, t.invocation_id, t.status AS attempt_status, t.turn_id,
       t.error_code, t.error_message, t.retryable, t.adopted_epoch
FROM workflow_steps s
LEFT JOIN workflow_agent_turns t ON t.run_id = s.run_id AND t.step_id = s.step_id
WHERE s.run_id = 17 AND s.kind = 'EXECUTE'
ORDER BY s.step_id, t.attempt_no;
```

在 PyCharm 先调试 `LatestTests.test_empty_then_started_then_completed`。在 `begin` 返回、`latest` 入口和 `complete` 返回处停下，观察同一条记录的 `invocation_id` 保持不变，`turn_id` 从空变成 `sdk-turn`。随后逐组运行。

```sh
# 现有功能应全部通过
../.venv/bin/python -m unittest tests.workflow.test_execution_journal tests.test_init_db -v

# 第 1 步先跑最近一次尝试。第 2 步对照本文的 SDK 故障回放。
../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests -v

# 第 3～6 步可直接验证异常、失败事务、接管决策和退避时间。
../.venv/bin/python -m unittest tests.workflow.journal_lab.FailureTests \
  tests.workflow.journal_lab.PolicyTests tests.workflow.test_recovery -v

# 第 7 步先验证到期重领。该组只验证领取，不调用第二次 begin。
../.venv/bin/python -m unittest tests.workflow.test_retry_claim -v

# 重试登记与并发保护。第二条命令复测到期后再次登记、三次失败后停止。
../.venv/bin/python -m unittest tests.workflow.test_execution_journal.BeginRetryTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.RetryQueueTests -v

# 旧成功采纳、失租、到期重试与适配器联调。
../.venv/bin/python -m unittest tests.workflow.journal_lab.AdoptionTests \
  tests.workflow.test_worker_recovery tests.workflow.test_harness -v
```

[journal_lab.py](../tests/workflow/journal_lab.py) 共 15 个验收用例，分 5 组。事件解析与 Worker 接线由上面的另外两组测试覆盖。失败事务组会故意让 outbox 写入报错，要求整批回滚。重试组先验证提前 1 毫秒不可领，再走完 3 次失败。采纳组检查未采纳时 `finish` 拒绝旧成功，采纳后只创建一次验收。组内用时间参数模拟等待，不调用付费模型。最后再跑 `./infra/test.sh` 以及心跳和续租用例，确认原有路径保持正常。
