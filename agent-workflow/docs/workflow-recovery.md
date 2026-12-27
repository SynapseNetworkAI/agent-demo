# 第 06 题 · 租约续期、中断重试与并发接管

[学习顺序](next-steps.md) · [领取事务](workflow-claim.md) · [Worker 调用链](workflow-worker.md) · [续租测试](../tests/workflow/renew_lab.py) · [心跳手写步骤](#heartbeat) · [分组自测](#heartbeat-tests)

**先拿到执行权，再判断能否重做。** 旧 Worker 失去租约后，只能停止调度、尽力取消在途工作，并保留可核对的记录。它不能直接调用 Agent、重新入队、切换 Harness 或修改任务阶段。其他 Worker 也要先赢得 `claim`，才能决定下一步。

| 当前进度 | 可以从哪里验证 |
| --- | --- |
| 已实现 | [SQLiteWorkerStore](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 支持查询、原子领取、过期接管与提交执行结果。仓储默认只领 `EXECUTE`，正式入口显式启用全部步骤 |
| 已接入 | [Worker._recover_or_execute](../src/agent_workflow/workflow/scheduling/runner.py) 根据最近一次登记选择首次执行、重试、采纳、暂停或阻塞，领取次数不会直接决定重发 |
| 已实现 | [SQLiteWorkerStore.renew](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 能给有效的最新票据续租，12 个 [RenewTests](../tests/workflow/renew_lab.py) 可复测 |
| 已实现 | [LeaseHeartbeat](../src/agent_workflow/workflow/scheduling/heartbeat.py) 在领取后启动，`run_once` 在提交前停止心跳，失租时放弃提交。测试见 [heartbeat_lab.py](../tests/workflow/heartbeat_lab.py) |
| 已接入 | [执行日志与有限重试](execution-journal.md) 用同一张最终票据记录失败或采纳旧成功。[恢复测试](../tests/workflow/test_worker_recovery.py)覆盖退避、接管和失租 |

## 1. 从 AG-3 看租约为什么会过期

这次运行的本地记录使用东八区时间。把 Worker 的计时起点与 SDK 的计时起点分开看。

| 2026-12-25 | 现场事实 | 对恢复的影响 |
| --- | --- | --- |
| 19:49:06.328 | `worker-01` 领取 `execute-1`，`epoch=1`，租期 180 秒 | 领取事务提交后开始消耗租期 |
| 19:50:05 | 执行日志写入 `STARTED` | 启动、调试、前置命令也会消耗租期。此刻无法证明业务输入已发送 |
| 19:50:06.521 | SDK 出现 `turn/start` | 从领取到此时已过去约 60 秒 |
| 19:52:06.328 | 租约到期 | 旧票据失效，即使还没人接管 |
| 19:53:15.669 | SDK 出现 `turn/end`，原因为 `completed` | 结果晚到 69.341 秒。SDK 有回答，工作流仍需核验本步的实际产物 |

[Worker 入口](../src/agent_workflow/workflow/worker.py) 当时给 DeepSeek 分配了请求超时 120 秒加 60 秒的租期。一次 Agent 调用可经过多步工具和模型往返，单次请求超时无法限定整轮墙钟时间。

[ExecutionJournal.complete](../src/agent_workflow/workflow/persistence/turn_store.py) 会拒绝过期持有人的结果。`run_once` 捕获 `ExecutionInterrupted` 后试图提交暂停，`finish` 再次发现票据已过期，返回 `False`。所以任务仍为 `EXECUTING`、步骤仍为 `RUNNING`、调用仍为 `STARTED`，步骤错误为空。现场的 SDK 会话记录提供了恢复线索，不能据此宣告已经生成有效 Git 候选。

**处理这个案例时先保留凭据。** 由新持有人按任务、步骤、原代次和 SDK 会话核对对应轮次。能确认其结果就继续核验工作区，缺少可核验的候选就按业务规则受阻，无法确认归属就暂停。不要因为缺少 `COMPLETED` 而重新发起相同请求。

<a id="renew"></a>

## 2. 复习一次 renew

[Lease](../src/agent_workflow/workflow/domain/store.py) 是不可变的领取快照。第一次由 `claim` 创建，此后心跳保存最近一次 `renew` 返回的票据，`finish` 用这张票据提交。在 `run_once` 的 `finally` 中观察 `stop` 返回的票据。

### 一组可用断点复现的数字

| 时刻（毫秒） | 动作 | 截止点（毫秒） | 预期 |
| --- | --- | --- | --- |
| 1 125 | A 领取 30 000 毫秒 | 31 125 | `owner=A, epoch=1, run_version=2` |
| 11 456 | A 用首次票据续租 30 000 毫秒 | 41 456 | 从本次检查时刻开始计算。旧票据仍保存 31 125 |
| 21 789 | 延迟到达的旧心跳仍拿 31 125 续租 | 41 456 | 旧截止点与数据库不一致，返回 `None` |
| 21 789 | A 用最新票据续租 30 000 毫秒 | 51 789 | 只有截止时间发生改变 |
| 31 125 | B 按第一次的截止点尝试接管 | 51 789 | 数据库中的新租约仍有效，领取失败 |

另开一个无续租的用例。`now=31_124` 仍有效，`now=31_125` 开始允许接管。SQLite 在这两个时间点的整秒文本完全相同。参照 [lease_parts](../src/agent_workflow/db_time.py) 和 [步骤读取逻辑](../src/agent_workflow/workflow/persistence/sqlite_tasks.py)，同时核对东八区日期文本与三位 `lease_fraction`。例如 41 456 毫秒对应 `1970-01-01 08:00:41` 和 `456`。

### 方法契约

调试时先区分**三份数据**。`self` 是仓储，保存数据库路径和执行配置。`ticket.owner` 是调用者声称的持有人。`workflow_steps.owner` 才是数据库当前记录的持有人。判断时要在同一写事务里比较后两者。[get](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 会自行打开读取事务，适合在提交后核对结果。

```mermaid
flowchart TD
    In["心跳提交一张 Lease"] --> T{"ttl 是正整数毫秒吗"}
    T -->|否| Invalid["ValueError"]
    T -->|是| Valid{"事务中核对归属、版本、代次和截止点，票据仍有效吗"}
    Valid -->|否| Reject["返回 None，停止提交"]
    Valid -->|是| Later{"目标截止点晚于现在的截止点吗"}
    Later -->|否| Same["返回仍有效的票据，期限不变"]
    Later -->|是| Write["只延长截止时间"]
    Write -->|提交成功| New["返回新 Lease，旧票据失效"]
    Write -->|竞争落败| Reject
    Write -->|数据库异常| Error["回滚并向外报告异常"]
```

- `ttl` 是正整数毫秒。与 `claim` 一致，零、负数、浮点数和布尔值抛出 `ValueError`。
- 在同一个短写事务中核对执行配置、任务阶段和版本、步骤类型与状态、复合主键、持有人、代次、旧截止时间及有效期。快照检查和更新之间不能释放写锁。完成后通过独立连接重读验证。
- 只有 `now < lease_until` 且数据库仍认可这张票据才允许续租。失效、错配或并发落败时返回 `None`，不补领。数据库异常向外传播，心跳线程保留原异常，在主线程 `stop` 中抛出 `LeaseRenewalError`，禁止提交。
- **本练习的约定**是有效期只延长。目标截止点为 `now + ttl`。如果它没有超过原值，先确认票据仍有效，再原样返回，不缩短期限。成功续租只修改 `lease_until` 和 `lease_fraction`。任务版本、步骤代次、持有人、修复预算、业务时间和事件均不变。
- 新票据提交成功后才可交给调用方。即使 `owner`、`epoch` 都相同，旧票据也不能覆盖一次更新后的截止点。`finish` 已经检查这一点。
- 测试中的 `now` 是可控时间。真实环境若长时间等待 SQLite 写锁，进事务前采集的时间可能过旧。后续可限制等待，在锁内用可注入时钟复核或放弃本次操作，不使用过期采样继续写入。

### PyCharm 调试路线

以下命令在 `agent-workflow/` 运行。测试只用临时库，不读工作队列，不需要真实密钥。

```sh
# 先调一个测试，观察 ticket、now、ttl，然后查看第二个连接读到的步骤。
../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests.test_renew_extends_only_the_deadline -v

# 再跑整个续租练习。
../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests -v

# 对照领取、接管暂停和提交的现有行为。
../.venv/bin/python -m unittest tests.workflow.test_workflow_lease.ClaimTests tests.workflow.process_lab.ProcessTests tests.workflow.test_workflow_finish -v
```

按[练习文件](../tests/workflow/renew_lab.py)的顺序完成 12 个用例。先看正常延期和参数，再看毫秒边界、票据与任务归属，最后看两个连接竞争与事务回滚。双线程测试用 `Barrier` 同时放行，两种获胜顺序都允许。调试并发时建议使用日志断点，避免暂停线程耗尽屏障或写锁的等待时间。

<a id="heartbeat"></a>

## 3. 手写 LeaseHeartbeat 并接入 run_once

`renew` 每次只尝试续租一次。调用结束后，数据库不会自行延长租约。`LeaseHeartbeat` 要解决的问题是，主线程卡在 `session.run(prompt)` 的几十秒内，谁能按时发起下一次续租？

**一个成功领取的步骤配一个心跳对象。** 主线程负责启动、处理任务、回收线程、提交结果。心跳线程只负责等待、续租和保存最新票据。`PollingWorker` 在常驻模式下负责寻找下一条工作，与本次续租互相独立。接管与首次领取共用同一个心跳周期。

### 3.1 跟着两条线程读一次执行

```mermaid
sequenceDiagram
    participant W as Worker 主线程
    participant H as LeaseHeartbeat
    participant D as SQLite
    participant S as Agent SDK
    W->>D: claim 并重读快照
    D-->>W: Lease A1
    W->>H: start，交入 A1
    par 业务线程
        W->>W: 首次执行或先核对上次尝试
        opt 已允许发起调用
            W->>D: 复核所有权并登记 STARTED
            W->>S: session.run
            S-->>W: 返回结果或异常
            W->>W: 成功时核实候选，失败时暂存异常
            opt SDK 成功
                W->>D: complete 保存回执与可用引用
            end
        end
    and 独立心跳线程
        loop 等待间隔后且未收到停止信号
            H->>D: 独立连接，带最新票据 renew
            D-->>H: 最新票据或失租
        end
    end
    W->>H: finally 中 stop 并等待线程退出
    H-->>W: 最新票据、失租标志或保留的异常
    alt 仍有有效票据且有可提交的决定
        alt 已登记的失败
            W->>D: record_failure_outcome 独立提交
        else 旧成功或普通结果
            opt 已核实旧候选
                W->>D: adopt 授权当前代次使用旧回执
            end
            W->>D: 普通结果或采纳成功时由 finish 再核对票据
        end
        D-->>W: 提交成功或票据已失效
    else 失租
        W->>W: 返回 LEASE_LOST
    else 续租或时钟异常
        W->>W: 抛出 LeaseRenewalError，不提交
    end
```

从 [scheduling/runner.py](../src/agent_workflow/workflow/scheduling/runner.py) 的 `DefaultWorkflowRunner.run_once` 开始。手写前先在纸上推演，领取时间是 1 125 毫秒，租期是 30 000 毫秒，间隔是 10 000 毫秒。

| 时间（毫秒） | 主线程 | 心跳线程 | 数据库租约截止点 |
| ---: | --- | --- | ---: |
| 1 125 | 领取后拿到票据 A1，启动心跳 | 等待第一个间隔 | 31 125 |
| 11 125 | 仍在等待 SDK | 用 A1 续租，得到 A2 | 41 125 |
| 21 125 | 仍在等待 SDK | 用 A2 续租，得到 A3 | 51 125 |
| 22 000 | Agent 返回，要求停止心跳 | 等待被唤醒，退出 | 51 125 |
| 22 001 | 取得 A3，调用 `finish` | 已退出 | 提交成功后清空 |

A1、A2、A3 是同一代次的三份快照，`owner`、`epoch`、任务版本均不变。在 22 001 时 A1 按时间还没过期，但它记录的 31 125 与库内的 51 125 已经不同。**即使任务只花 21 秒，也必须用 A3 提交。**

### 3.2 先决定状态由谁维护

| 状态 | 放在哪里 | 谁读写 |
| --- | --- | --- |
| `work.ticket` | 本次领取的 `ClaimedStep` | 原始票据只读，用于构造心跳 |
| `ticket` | 本次 `LeaseHeartbeat` | 运行期间只有心跳线程替换引用。主线程等线程结束后再读 |
| 停止信号 | 每个对象单独创建的 `threading.Event` | 主线程发出信号，心跳线程等待信号 |
| 线程句柄 | 本次心跳持有的 `threading.Thread` | 主线程负责启动和等待退出 |
| `_lost` | 本次心跳私有状态 | 已知租约失效，禁止提交 |
| `_error` | 心跳线程写、主线程读 | 保存续租或时钟异常。`join` 之后通过异常链传回主线程 |
| `policy`、`now_ms`、`store` | 从 Runner 传入 | 复用同一个配置、时钟函数与仓储。每次 `renew` 单独开连接 |

只有一个线程更新票据，另一个线程等待它退出后才读取，第一版不需要额外给票据加锁。不能用“线程已停止”代替“租约已丢失”。任务提前结束时心跳也会停止，票据仍可能有效。

### 3.3 start 如何让两个线程同时工作

1. `LeasePolicy.__post_init__` 在领取前检查两个时长均为正整数毫秒，且 `0 < renew_interval_ms < ttl_ms`。配置不合法时抛出 `ConfigurationError`，不启动线程。使用实际传入的 `LeasePolicy`，DeepSeek 分支会按请求超时调整租期。
2. 在 `start` 中用本模块导入的 `Event` 创建专用停止信号。准备初始票据、失租标记和线程句柄，避免新线程启动时读到未初始化的状态。
3. 将 `_renew_loop` 这个方法交给 `Thread` 作为入口。注意方法引用与直接调用的区别。若在主线程先执行循环，`_process` 就没有机会开始。
4. 启动后返回，让主线程马上处理任务。这里不等待线程结束。每次领取创建新对象，避免上一次任务留下的停止信号影响下一次。

### 3.4 _renew_loop 在什么时刻续租

```mermaid
flowchart TD
    Start["心跳线程开始"] --> Wait{"等待一个间隔或停止信号"}
    Wait -->|收到停止信号| Done["结束线程"]
    Wait -->|超时| Clock["读取当次 now_ms"]
    Clock --> Renew["用最新票据和 ttl_ms 调用 renew"]
    Clock -->|时钟异常| Error["保存原异常到 _error，禁止提交"]
    Renew -->|返回 Lease| Update["接收新票据，保留原代次"]
    Renew -->|返回 None| Lost["标记失租，禁止自行重领"]
    Renew -->|数据库异常| Error
    Update --> Wait
    Lost --> Done
    Error --> Done
```

- **先等再续。** `Event.wait` 的参数用秒，10 000 毫秒要换算为 10 秒。返回 `True` 表示有人通知停止，返回 `False` 表示等满本轮间隔。`sleep` 无法被停止信号提前唤醒。
- **每次取新时间。** 传给 `renew` 的 `now` 和 `ttl` 仍然用毫秒。取时要放在等待之后。实际运行还要留出调度延迟和数据库写锁等待时间，锁等待造成的时间偏差见第 2 节。
- **一次只续一次。** 等数据库返回并保存最新票据，再开始下一次等待。不要为每次心跳再创建线程，也不要持有数据库事务等待 SDK。
- **区分失租和故障。** `renew` 返回 `None` 表示已失租。时钟或数据库异常会保留在 `_error` 中。`join` 只等待线程退出，主线程要在 `stop` 中执行 `raise LeaseRenewalError(...) from ...` 才能保留原因。旧 SDK 仍可能执行，心跳线程没有重发任务的权限。

### 3.5 stop 为什么先通知再等待

```mermaid
sequenceDiagram
    participant W as 主线程
    participant H as 心跳线程
    participant D as SQLite
    H->>D: 用 A1 发起续租
    W->>H: Agent 已返回，发出停止信号
    Note over W: 等待心跳线程退出
    D-->>H: 已提交，返回 A2
    H->>H: 保存 A2，发现停止信号，退出
    H-->>W: 等待结束，可读取最终状态
    alt 续租或读取时钟失败
        W->>W: stop 抛出 LeaseRenewalError
    else 已失租或到期
        W->>W: stop 返回 None，run_once 返回 LEASE_LOST
    else 仍有有效票据
        W->>D: 用 A2 和新时间调用 finish
        D-->>W: 返回最终提交结果
    end
```

如果心跳正在等待，`Event.set` 会立即唤醒它。如果正在写数据库，信号只能阻止下一轮，不能撤销已经发出的续租。此时 `stop` 要用 `Thread.join` 等最后一次写入结束，随后再检查失租标记和截止时间。已失租或到期返回 `None`，时钟及续租异常抛出 `LeaseRenewalError`。短任务没续过租时返回仍有效的原票据。

### 3.6 最后再接入 run_once

在 `_claim_one` 返回有效的 `work` 后创建并启动心跳。用已有的 `_process` 负责业务分派，保留已有的 `ExecutionInterrupted` 处理。已启动的心跳在 `finally` 中统一停止，提交判断放到清理完成之后。不要在 `finally` 里直接返回，否则可能掩盖原始异常。

| 处理结果 | 心跳停止后的动作 |
| --- | --- |
| 无候选、领取失败或快照失效 | 不创建心跳，不调用执行器和 `finish` |
| 正常得到 `StepResult` | `finish` 接受后返回 `COMPLETED`、`BLOCKED` 或 `PAUSED`，票据被拒绝返回 `LEASE_LOST` |
| 已核实旧成功 | `adopt` 成功后才可 `finish`，任何一次被拒都停止提交 |
| 捕获到 `AttemptInterrupted` | 由失败事务记录本次尝试，返回 `RETRY_SCHEDULED`、`PAUSED`、`BLOCKED` 或 `LEASE_LOST`，跳过 `finish` |
| 捕获到其他 `ExecutionInterrupted` | 保存脱敏原因，提交暂停成功后才报告 `PAUSED` |
| 已确认失租 | 即使 Agent 返回成功也跳过 `finish`，本轮返回 `LEASE_LOST` |
| 续租或时钟故障 | 主线程抛 `LeaseRenewalError`，通过 `__cause__` 定位原始异常 |
| 未预料的业务异常 | 先清理线程再原样抛出。清理也报错时，通过 `add_note` 将清理信息附在原异常上 |

详见[调度结果与异常边界](workflow-worker.md#outcomes)。[双重故障测试](../tests/workflow/test_worker_outcomes.py)同时注入处理阶段的 `TypeError` 和清理阶段的 `LeaseRenewalError`，检查主异常身份、附注和零提交。

本次先做到失租后阻止工作流提交。还在等待的 SDK 调用可能继续运行。以后若 SDK 支持协作取消，可另设通知通道，停止后仍要核对外部副作用。

<a id="heartbeat-tests"></a>

### 3.7 用例顺序和 PyCharm 断点

进入 `agent-workflow/`，按顺序执行。测试源码见 [heartbeat_lab.py](../tests/workflow/heartbeat_lab.py)。

```sh
# 先让短任务可以马上停下，不触发续租。
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests.test_stop_before_first_tick_returns_original_ticket -v

# 再观察第二次续租是否使用第一次返回的票据。
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests.test_two_ticks_use_latest_ticket_and_fresh_time -v

# 分别验证心跳线程和 run_once。
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests -v
../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.RunnerHeartbeatTests -v
```

1. **11 个线程用例。** 在 `start` 启动线程的位置、`_renew_loop` 收到新票据的位置和 `stop` 等待结束后设断点。`TickSignal` 替换 `worker.Event` 模拟时间前进，线程和停止唤醒仍是真实的。连续续租用例特意换成 2 500 毫秒间隔和 45 000 毫秒租期，防止把示例值写死。
2. **观察并发。** `test_stop_waits_for_an_inflight_renewal` 让一次续租等到主线程发出停止信号才返回。`test_sqlite_finish_accepts_only_the_last_ticket` 使用临时 SQLite，验证旧票据与最新票据的提交结果。调试长时间暂停时可用日志断点，避免触发测试的 5 秒等待上限。
3. **6 个调度用例。** 用心跳替身核对 `start → _process → stop → finish` 的调用顺序。先观察空队列，再看正常完成、失租、暂停、异常、最终提交被拒绝。异常时也会先回收心跳线程。

<a id="takeover"></a>

## 4. 续租和接管撞在一起

A 与 B 都可以查到候选。只有写事务内的复核能授予执行权。下面假设 A 的旧截止点为 31 125，A 在 31 124 采样，B 在 31 125 采样。

```mermaid
sequenceDiagram
    participant A as Worker A 代次 1
    participant D as SQLite 写事务
    participant B as Worker B
    alt A 在到期前成功续租
        A->>D: renew，截止点延至 61124
        B->>D: 按原截止点竞争 claim
        D-->>B: 最新租约仍有效，返回 None
    else B 到期后先接管
        B->>D: claim 同一个步骤
        D-->>B: epoch 2，任务版本递增
        A->>D: 旧心跳或迟到的 finish
        D-->>A: 拒绝，代次与票据失效
        A->>A: 停止业务动作，不能自行重试
        B->>B: 核对旧调用是否仍在执行
    end
```

- `epoch` 是隔离令牌。两个进程都叫 `worker-01` 时，也能区分已经被替换的持有人。单独检查 `owner` 不够。
- 租约只约束执行权。数据库可以拒绝 A 的更新，无法撤销已经发出的模型请求、工具调用或 Git 写入。B 若直接重跑，仍可能出现两个 Agent 同时改文件。
- 将来按 `run_id/step_id/epoch` 建立独立工作区。只有持有效票据者才能发布候选。相同 SDK 会话要确认旧调用已经结束后再恢复。外部写入使用能跨重试复用的业务操作标识，按目标仓库、候选提交及操作类型核对远端结果。不能把每次变化的 `epoch` 单独当成业务去重键。

<a id="recovery"></a>

## 5. 中断后如何决定是否重试

**恢复决策属于新持有人。** 过期只是重新竞争的条件。A 失租退出后，B 必须经过普通的 `next_step → claim → get`。如果 B 核对现场时也失租，同样停止。[恢复决策](execution-journal.md#decisions)只读证据，写操作由持有最终票据的 Worker 发起。

```mermaid
flowchart TD
    Q["调度器查询候选"] --> C{"claim 成功且重读匹配？"}
    C -->|否| EXIT["退出本轮，等待正常调度"]
    C -->|是| H["启动心跳"]
    H --> R{"首次领取，还是接管或重试？"}
    R -->|首次| B{"仍有尝试预算？"}
    R -->|接管或重试| K["Worker 读取记录并核实产物，再由 RecoveryManager 决策"]
    K -->|已完成且证据匹配| RESTORE["恢复结果，不调用模型"]
    K -->|没有登记或安全重试已到期| B
    K -->|不可重试或已耗尽预算| BLOCK
    K -->|未知或旧调用仍在运行| HOLD["暂停待核实"]
    B -->|耗尽| BLOCK["记录受阻原因"]
    B -->|有余额| BEGIN["事务复核执行权，登记本次尝试"]
    BEGIN -->|失租或冲突| LOST["只记诊断，不重发、不换 Harness"]
    BEGIN -->|允许| CALL["事务外调用 Agent"]
    CALL -->|完成| DONE["核实结果与候选"]
    CALL -->|明确可重试且有余额| WAIT["准备延迟重试"]
    CALL -->|结果不明| HOLD
    CALL -->|不可重试或耗尽| BLOCK
    RESTORE --> DONE
    DONE --> STOP["停止心跳，取最新票据"]
    WAIT --> STOP
    HOLD --> STOP
    BLOCK --> STOP
    STOP -->|失租| LOST
    STOP -->|有效| MODE{"提交方式"}
    MODE -->|旧成功| ADOPT{"adopt 复核通过？"}
    ADOPT -->|否| LOST
    ADOPT -->|是| SAVE
    MODE -->|其他结果| SAVE{"finish 或失败事务复核并提交"}
    SAVE -->|失效| LOST
    SAVE -->|成功| EXIT
    LOST --> CLEAN["清理心跳并退出，不能改业务状态"]
```

### 按中断位置选择恢复动作

| 上次留下的证据 | 新持有人的判断 | 合法动作 |
| --- | --- | --- |
| 没有调用记录 | 确认该版本遵循先登记后调用，且没有未核实的外部改动 | 允许在预算内执行。旧版缺日志时先核实现场 |
| `STARTED`，超时或断电 | 可能刚登记还没发送业务输入，也可能仍在执行或已写入远端 | 按原 SDK 会话、轮次、工作区和操作记录核实。无法确认就暂停 |
| 已确认失败且重做安全 | 例如确认发送前失败，或外部服务已确认未产生副作用 | 在预算内延迟重试。网络超时本身不能作为这个结论 |
| `COMPLETED`，步骤尚未提交 | 核对结果和产物是否属于同一任务、步骤、原代次及调用 | 能恢复就只补交结果。证据不足时暂停，不能再调用一次来猜 |
| 步骤已提交，回执丢失 | 重新读取步骤、版本和事件 | 承认已有结果，不重复登记候选、扣预算或创建下一步 |

### 两种计数与一个代次

| 名称 | 归属和建议规则 |
| --- | --- |
| `epoch` | 已有字段。每次成功领取递增，单纯核对恢复证据也会领取。续租不递增 |
| `attempt_no / max_attempts` | 每条尝试保存序号，`workflow_steps` 保存上限，默认 3 含首次。累计次数由同一步骤的日志行数得出。续租、核实、直接恢复都不增加尝试次数 |
| `retries_left` | 已有的工单修复余额。只在验收明确失败并创建下一次修复步骤时扣减。`execute-2` 有自己的技术重试预算 |

第一次、第二次明确可重试的失败可分别等待 5 秒、30 秒。这是 `RetryPolicy` 的默认退避时间。由**仍持有有效票据**的一方在同一事务记录失败、清空租约、写入 `next_retry_at`，并把原步骤放回 `PENDING`。工单保持 `EXECUTING`。`next_step` 和 `claim` 都复查等待时间，调度器按原队列竞争。最后一次失败进入 `BLOCKED`，不要生成永远无法领取的待执行步骤。每次等待都释放连接和写锁。

### 已有表结构与待实现的边界

- [执行日志](../sql/schema.sql) 按 `(run_id, step_id, epoch)` 唯一。每代最多一条尝试，`invocation_id` 全程保留。[begin](execution-journal.md#retry-begin) 在写锁内重读上次登记。首次使用序号 1，允许重试时取上次 `attempt_no + 1`。只领取未登记的代次不占用尝试次数。
- 迟到的结果只能追加到**原尝试**的留痕中，核对原代次、调用 ID 和会话，不能覆盖其他尝试或更改任务、绑定、候选、租约与重试余额。数据库不可用时至少保留脱敏进程日志，不能依赖已经失效的 `finish` 来记录错误。
- `finish` 只接受本代成功，或已由本代 [adopt](execution-journal.md#adoption) 采纳的旧成功。不能删掉代次校验，也不能改写旧记录的 `epoch` 来冒充本轮执行。
- 看板要分开展示业务阶段、步骤状态和最后一次尝试。可以显示“租约过期，待核实”“等待重试”“已暂停”和失败原因，避免只显示 `EXECUTING`。过期不能证明 Agent 已经停下。
- 切换 Harness 放在后续阶段。先确认旧调用终止、工作区及权限边界，再在事务中检查任务版本和执行权，记录交接并让旧票据失效。保留 Workflow 的 `session_id`，按执行配置保存各 SDK 的 `external_session_id`。目标配置的 Worker 重新领取后，恢复自己的会话或新建会话，传入目标、验收条件、已核实的提交和剩余工作。换配置不能绕过未确认的外部写入。

## 6. 完成这一阶段的自测

1. 能用两条连接复现 A 续租成功、B 接管成功两种互斥结局。用旧票据续租得到 `None`，提交得到 `False`。
2. 能解释同名 Worker、同一代次的过时心跳、迟到的 SDK 结果各由哪一层拦截。
3. 复测正常返回、抛异常、停止信号与续租并发、数据库异常。断言线程全部退出，失租后没有业务提交。
4. 运行[日志练习](../tests/workflow/journal_lab.py)，对照[执行日志时序图](execution-journal.md)复现未知结果、旧成功待提交和第三次失败。完成 Worker 接线后，再断言已完成和未知两条路径均不会重新调用模型。

回到[学习计划](python-agent-plan.md#worker-path)，每次只接入一层。
