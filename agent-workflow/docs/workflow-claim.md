# 第 06 题 · 手写 SQLiteWorkerStore，两个 Worker 如何竞争同一步

[从一张卡读懂两个入口](workflow-walkthrough.md) · [第二天状态图](python-agent/02-workflow.md#task05) · [领取入口](python-agent/02-workflow.md#task06) · [完整 Worker 流程](workflow-worker.md) · [并发测试清单](#claim-tests)

**从 [worker.main 的第 3 个断点](workflow-worker.md#debug) 进入 `next_step`。** 默认从 SQLite 队列中选择最早符合条件的步骤。先在前端看板提交任务，确认卡片为 `PENDING`，再启动 Worker。在 `claim` 中跟进首次领取的 `state.transition`，再检查任务版本、步骤代次和事件。双连接竞争请使用 [ClaimTests](../tests/workflow/test_workflow_lease.py)。

本文描述 [SQLiteWorkerStore](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 要实现和验证的行为。若不确定 `next_step` 在整个调度流程中的位置，先看[任务与步骤的区别](workflow-walkthrough.md#state-and-step)和[查询检查表](workflow-walkthrough.md#next-step)。对照下面四处已有代码，可以直接找到每一步的输入和输出。

| 先读哪里 | 带着什么问题读 |
| --- | --- |
| [SQLiteTaskStore.create、get、_transaction](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) | 任务提交后写了哪些行？读和写分别怎样打开事务？ |
| [WorkflowRun、WorkflowStep、StepKind、StepStatus](../src/agent_workflow/workflow/domain/entities.py) | 整张卡与一次具体工作的状态分别存在哪里？ |
| [WorkerStore 和 Lease](../src/agent_workflow/workflow/domain/store.py) | 查询返回什么？成功领取后需要把哪些字段交给调用方？ |
| [建表脚本](../sql/schema.sql) 与 [transition](../src/agent_workflow/workflow/domain/state.py) | 数据库已经约束了什么？哪些业务规则仍要在写事务中检查？ |

## 1. 从一张已提交的卡片开始

假设提交了 DISK-17，数据库分配 `run_id=17`。以下时间用相对毫秒表示。假设 A 在 `t=0` 成功领取，租期为 30,000 ms。

Worker 接口使用 Unix 毫秒。[存储层](../src/agent_workflow/db_time.py) 将截止时间拆成东八区的整秒文本 `lease_until` 和三位毫秒尾数 `lease_fraction`。例如截止时间为 `11:09:10.203`，到 `11:09:10.202` 时仍属于 A。查询候选与事务内复查都使用 `(lease_until, lease_fraction) <= (?, ?)`，先比较完整日期时间，同秒时再比较尾数。

| 核对位置 | API 提交后 | A、B 都查询后 | A 成功领取并提交后 |
| --- | --- | --- | --- |
| `workflow_runs.status` | PENDING | PENDING | EXECUTING |
| `version / retries_left` | 1 / 1 | 1 / 1 | 2 / 1 |
| `workflow_steps` 的主键 | (17, execute-1) | 不变 | 不变 |
| `kind / status` | EXECUTE / PENDING | 不变 | EXECUTE / RUNNING |
| `owner / epoch` | 空 / 0 | 空 / 0 | A / 1 |
| `lease_until / turn_id` | 空 / 空 | 空 / 空 | 30000 / 空 |
| `workflow_outbox` 最后一行 | seq 1，SUBMITTED | 不变 | seq 2，CLAIMED，run_version 2 |

`run_id` 标识整张卡，`(run_id, step_id)` 才能定位一次工作。不同任务可以都叫 `execute-1`。`epoch` 区分同一步的第几次领取，`version` 区分整张任务卡的版本。领取时还没执行 Agent Loop，所以这里没有新的 `turn_id`。

**第一次成功的返回值**可以在调试器中逐项核对。

```text
Lease
  run_id       17
  step_id      execute-1
  owner        A
  epoch        1
  lease_until  30000
  run_version  2
```

上表的 `seq` 和 `version` 恰好相同。它们分别表示本任务时间线的顺序和业务数据的版本，后续应独立维护。

## 2. 初始化和只读查询

### 第一步 · `__init__`

复用父类初始化数据库路径，保存本进程支持的 `supported_kinds`。第一版保留默认的 `StepKind.EXECUTE`，拒绝空集合和当前执行器尚不能处理的类型。API 和 Worker 应指向同一个已建表的 SQLite 文件。每次操作由父类打开独立连接，实例不长期持有连接或写锁。

### 第二步 · `next_step(*, now)`

输出是某一时刻的 `WorkflowStep` 快照或 `None`。打开父类的只读事务，按下面的顺序思考查询。读完就退出事务，让其他连接可以完成写入。

```mermaid
flowchart TD
    Q["用 run_id 关联步骤与任务"] --> K["只保留支持的步骤类型<br/>和允许的任务阶段"]
    K --> P["待领取集合<br/>PENDING 且 next_retry_at 为空或已到期"]
    K --> R["可接管集合<br/>RUNNING 且已到期"]
    P --> M["合并两个集合"]
    R --> M
    M --> T["排除同任务中另有<br/>RUNNING 步骤的候选"]
    T --> F["按步骤创建时间排序<br/>同一时间按复合主键排序"]
    F --> O{"能取到第一条吗？"}
    O -->|有| V["返回 WorkflowStep 快照"]
    O -->|空| N["返回 None"]
```

| 任务阶段 | 步骤类型和状态 | 本轮怎么处理 | 领取成功时是否调用 `transition` |
| --- | --- | --- | --- |
| PENDING | 首个 EXECUTE，PENDING | 可以首次领取 | 是，发送 `WorkflowEvent.CLAIMED` |
| EXECUTING | EXECUTE，RUNNING 未到期 | 跳过 | 无 |
| EXECUTING | EXECUTE，RUNNING 已到期 | 只允许接管这条原步骤 | 否，任务已在执行阶段 |
| EXECUTING | 重试原步骤 EXECUTE，PENDING | 到达 `next_retry_at` 后可领，同时清空等待时间 | 否，只更新领取代次和工单版本 |
| EXECUTING | 新的修复步骤 EXECUTE，PENDING | 上一轮结束且无其他运行步骤时可领 | 否，`TEST_FAILED` 已让任务回到执行阶段 |
| VERIFYING | VERIFY，PENDING 或 RUNNING 已到期 | 第一版跳过，接好验收器后再开放 | 否 |
| 其他阶段 | 残留步骤或其他类型 | 第一版跳过 | 无 |

- **先过滤再取一条**。队首是本机不支持的 VERIFY 时，后面的 EXECUTE 仍有机会执行。按 `workflow_steps.created_at` 排序，用复合主键打破时间相同的并列。
- **分清过期与结束**。`lease_until <= now` 代表旧租约失效，原步骤仍是 RUNNING。检查同任务的其他运行步骤时，排除候选自己，但要把其他已过期的 RUNNING 行也算进去。这样不会绕过待恢复的原步骤去启动下一步。
- **只映射步骤的列**。两张表都有 `status`、`created_at` 和 `updated_at`。可以只选步骤表的字段，按 [get 的转换方式](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 恢复 `StepKind`、`StepStatus`。整张卡的状态才用 `WorkflowState`。
- **第一次断点**。连续查两次应得到相同的步骤。此时 `owner` 仍为空，`epoch` 仍为 0，任务版本和时间线也不变。不要在这里等待或运行引擎。

## 3. 用一次短写事务领取

`claim(run_id, step_id, worker, *, now, ttl)` 接收候选的标识。调用方没有传旧的 `epoch` 和 `version`，所以条件更新使用的旧值必须在**领取事务内重读**。即使某个调用者跳过 `next_step` 直接调用 `claim`，也不能领取不符合条件的步骤。

```mermaid
flowchart TD
    A["申请领取指定步骤"] --> B["进入父类写事务<br/>BEGIN IMMEDIATE"]
    B -->|数据库忙，未取得写权限| E["交给外层退避处理"]
    B -->|取得写权限| C["同一连接重读任务、目标步骤<br/>和其他运行步骤"]
    C --> D{"仍可领取吗？"}
    D -->|否，尚未写入| N["结束事务，返回 None"]
    D -->|是| G{"工单首次从 PENDING 领取？"}
    G -->|是| H["调用 transition，得到 EXECUTING"]
    G -->|否| I["修复、重试或接管<br/>保持当前任务阶段"]
    H --> J["条件更新步骤，清空 next_retry_at<br/>登记持有人、代次和期限"]
    I --> J
    J -->|恰好更新一行| K["按旧版本更新任务，version 加一"]
    K -->|恰好更新一行| L["追加时间线事件<br/>记录新版本"]
    J -->|更新未命中| R["回滚整笔领取，不发票据"]
    K -->|更新未命中| R
    L -->|写入失败| R
    L -->|写入成功| M["提交事务"]
    M -->|成功| T["返回新 Lease"]
    M -->|失败| R
```

### 写之前，先回答三个问题

1. **谁在申请？** `worker` 是本次进程的持有人标识，不能为空。`ttl` 必须大于零，单位与 `now` 一致。先校验参数，再进入父类的 `_transaction(write=True)`。不要在里面重复开启事务。
2. **现在还能领吗？** 在同一条连接上重读，复用 `next_step` 的全部资格判断。不要在写事务里调用父类 `get`，它会另开连接。任务或步骤已消失、已完成、已被别人有效持有、同任务另一条步骤仍在运行，都不能拿票。
3. **这次领取触发业务迁移吗？** 只在任务为 `PENDING` 且是首个执行步骤时，把任务枚举、`WorkflowEvent.CLAIMED` 和当前修复余额交给 `transition`。余额为零仍可首次执行。修复和接管都不再发送该事件。

### 三次写入，共同提交

| 顺序 | 条件要核对什么 | 要写入什么 | 失败时怎么办 |
| --- | --- | --- | --- |
| ① 步骤 | 复合主键、原代次、允许的步骤状态。重试检查等待时间，接管检查旧租约 | `RUNNING`、新 `owner`、原 `epoch + 1`、`lease_until = now + ttl`、`next_retry_at = NULL`、更新时间 | 未命中不能继续。单行更新应恰好命中 1 行 |
| ② 任务 | 相同 `run_id`、事务内读到的原 `version` 和原阶段 | 目标阶段、原 `version + 1`、更新时间。修复余额不变 | 若未命中，必须撤销第 ① 步 |
| ③ 时间线 | 在同一写事务中确定本任务的下一个 `seq` 和唯一 `event_id` | 写入 `workflow_outbox`，包含事件类型、新任务版本、脱敏说明和时间 | 若插入失败，第 ①、② 步一起回滚 |

首次领取记录 `CLAIMED`，领取修复步骤或[到期的技术重试](execution-journal.md#retry-queue)记录 `STEP_CLAIMED`，过期租约接管记录 `STEP_RECLAIMED`。后两个是时间线事件，不属于 `WorkflowEvent`。票据中的 `run_version` 和 `epoch` 都用更新后的值。

**最容易写错的地方是提前返回。** 父类用 SQLite 连接的上下文管理器提交或回滚。还没有任何写入时，可以在发现竞争失败后返回 `None`。如果步骤已经写入而任务更新失败，在事务内部直接 `return None` 会正常退出，可能提交半份结果。应让异常离开事务触发回滚，再在事务外把明确的并发冲突转为 `None`。真实数据库错误继续交给外层处理。参见 [Python sqlite3 连接上下文管理器](https://docs.python.org/zh-cn/3.12/library/sqlite3.html#how-to-use-the-connection-context-manager)。

领取事务内不调用模型、工具或测试程序。等提交成功，再由 [DefaultWorkflowRunner._claim_one](../src/agent_workflow/workflow/scheduling/runner.py) 调用 `get`，核对新快照与票据。拿不到票据或核对失败，本轮不进入引擎。

## 4. 为什么两个 Worker 同时查询也只有一个赢家

假设 A 和 B 在同一台机器上，各自打开同一份 SQLite 文件。两者都刚刚查到任务 17，租期内都想领取 `execute-1`。这里让 A 先取得写权限，实际运行时 B 也可能先取得。

```mermaid
sequenceDiagram
    participant A as Worker A
    participant DB as 同一份 SQLite
    participant B as Worker B
    A->>DB: next_step 只读，随后退出读事务
    DB-->>A: 17 / execute-1，epoch 0
    B->>DB: next_step 只读，随后退出读事务
    DB-->>B: 17 / execute-1，epoch 0
    A->>DB: claim，BEGIN IMMEDIATE 成功
    B->>DB: claim，申请写事务
    Note over DB,B: A 未提交时，B 无法同时取得写权限
    A->>DB: 重读后登记 owner A、epoch 1、version 2，追加事件
    A->>DB: COMMIT
    DB-->>A: Lease 已生效
    alt B 等到写权限且 A 租约仍有效
        B->>DB: 重读 17 / execute-1
        DB-->>B: RUNNING，owner A，尚未到期
        B->>DB: 不做任何修改，结束事务
        Note over B: claim 返回 None，不运行引擎
    else B 等待超时
        Note over B: 数据库忙，退避后重新查询
    end
```

这条路径依靠三层检查。

1. **同一时刻只有一个写事务**。SQLite 允许多个连接同时读。父类写事务使用 `BEGIN IMMEDIATE`，开始时就申请写权限。其他写入者可能等待，也可能遇到 `SQLITE_BUSY`。这是同一数据库文件的写入限制，不是对某行加锁。见 [SQLite 事务说明](https://www.sqlite.org/lang_transaction.html) 和 [连接隔离](https://www.sqlite.org/isolation.html)。
2. **拿到写权限后重新判断**。只靠写入串行仍有漏洞。如果 B 拿着旧快照，无条件把 `owner` 更新成自己，A 和 B 会先后认为自己成功。B 必须重新看到 A 已经写入的 `RUNNING` 和有效截止时间，并拒绝覆盖。条件更新及受影响行数是最后一道检查。
3. **同一张卡也要互斥**。复合主键只防止重复插入同一编号，`workflow_claim` 只是查询索引。它们都允许同一 `run_id` 有多个不同的 `step_id`。举例说，A 已领 `execute-1` 时，B 即使直接指定另一条待执行步骤，也要在写事务里被同任务互斥检查挡住。不同任务可以在各自提交后并行执行耗时工作。

若 A 写了一半发生异常，事务回滚，B 取得写权限后看到的仍是原来的待执行步骤。若 B 等待写锁超时，不能凭异常推断 A 已成功，也不能把它当作空队列。先退出这轮调度，再读最新状态。

## 5. 过期后为什么允许再次领取

租约限制的是**同一时刻谁拥有有效执行权**。Worker 可能崩溃，若永不允许再次领取，任务就会一直卡住。下面假设第一次领取后没有心跳，B 在到期点接管。

| 相对毫秒 | 动作 | 数据库与预期结果 |
| ---: | --- | --- |
| 0 | A 首次领取 | owner=A，epoch=1，lease_until=30000，version=2 |
| 29999 | B 申请同一步 | 返回 `None`，版本、代次和事件数均不变 |
| 30000 | A 尝试续租或提交 | 到期点已经失效，`renew` 返回 `None`，`finish` 返回 `False` |
| 30000 | B 接管原步骤，租期仍为 30000 | owner=B，epoch=2，lease_until=60000，version=3，任务仍是 EXECUTING |
| 35000 | A 从阻塞中恢复，带旧票据提交 | 持有人、代次、版本和期限都不匹配，拒绝写入 |

- **为什么需要 `epoch`？** 如果进程重启后仍使用同一个名字 A，单看 `owner` 无法区分旧进程和新进程。每次重新领取都增加代次。续租只延长有效期，代次与任务版本保持不变。
- **谁负责核对旧票据？** `finish` 和 [renew](workflow-recovery.md#renew) 在各自的写事务中核对任务、步骤、`RUNNING`、持有人、代次、任务版本和当前有效期。判定过期要看数据库中的最新期限。若 A 在 10000 ms 成功续租到 40000 ms，B 在 30000 ms 就不能接管。若 B 先接管，则由 B [核对旧调用](workflow-recovery.md#recovery)，A 不能自行重做。
- **什么时候读时间？** `next_step` 和 `claim` 分别读取时间，避免拿查询时刻去决定领取。现有接口把 `now` 作为参数传入，适合可控时钟测试。实际等待写锁可能消耗租期，执行前应重新核对时间。后续需要严格处理锁等待时，可让仓储在取得写权限后调用注入的时钟，尤其是续租和完成提交。
- **会不会真的执行两次？** 有可能。旧进程可能还在等待模型，或者已写入文件却没来得及 `finish`。接管后优先核对步骤对应的会话、工作区和远端记录。外部写入需独立的操作标识和去重机制，无法确定结果时暂停核查。租约本身不保证模型、工具或 PR 只调用一次。

<a id="claim-tests"></a>

## 6. 自己手写时怎样验证

[test_workflow_lease.py](../tests/workflow/test_workflow_lease.py) 包含 `WorkerStoreInitTests`、`NextStepTests` 和 `ClaimTests`。[RetryClaimTests](../tests/workflow/test_retry_claim.py) 用实际失败事务验证到期重领。测试用 [prepare_database](../tests/sqlite_fixture.py) 初始化临时文件，两条连接指向同一个文件，使用真实提交返回的 `run_id`，文中的 17 只是示例。

| 实现到哪一步 | 先写的测试 | 观察什么 |
| --- | --- | --- |
| `__init__` | 空的支持集合、尚未接入的步骤类型 | 初始化时发现配置错误。正常构造不会建表或启动线程 |
| `next_step` | 空库、提交一张卡、连续读取两次 | 先返回 `None`，随后两次都得到同一步。数据库三个位置与第 1 节一致 |
| `next_step` | 最早的步骤不支持，后面有可领取任务 | 跳过不支持的步骤。创建时间相同时结果顺序稳定 |
| `claim` | A 领取，B 不重新查询直接申请同一步 | 只返回一个有效票据，数据库状态与第 1 节最后一列一致 |
| `claim` | A、B 真正并发 | 两个连接都看到候选，只提交一次领取。交换执行顺序也应满足断言 |
| `claim` | 同一任务准备两条候选，另一任务也有一条 | 第一张卡最多一条 RUNNING，第二张卡仍可领取。过期时只接管原步骤 |
| `claim` | 在临时库拒绝写入领取事件 | 步骤恢复 PENDING、owner 为空、epoch 为 0，任务仍是版本 1，只有 SUBMITTED |
| `claim` | 到期前 1 ms、恰好到期、同名进程重领 | 边界前失败，到期可接管，同一步代次递增，修复余额不变 |
| 接入 `renew / finish` 后 | A 成功续租、B 接管后 A 迟到提交 | 分两组测试。续租延后可接管时间，旧票据不能改写新持有人的结果 |

### 让并发测试真的发生竞争

1. 主线程先提交一张卡。准备两个线程，各用自己的仓储实例，路径相同，连接独立。参考[会话并发测试](../../agent-harness/tests/session/sqllite/test_turn_store.py)。
2. 两个线程分别调用 `next_step`，记录读到的复合主键，退出各自读事务。让两个线程在 `threading.Barrier(2)` 会合，设置超时防止测试卡住。**会合点放在查询之后、申请写事务之前**。若 A 持有写锁后再等 B 也取得写锁，双方会一直互等。
3. 同时放行，两个线程使用不同的持有人、相同的测试时刻和正数租期调用 `claim`。先启动两个任务，再等待两份结果。测试不指定 A 必须获胜。正常短事务竞争应得到一张 `Lease` 和一个 `None`，锁超时要单独暴露，不能当作竞争失败让测试通过。
4. 再用独立连接调用 `get(run_id)` 和 `events(run_id, after_seq=0, limit=20)`。票据的 `owner / epoch / run_version` 应和库里一致。时间线应只有提交与领取两条事件。此时引擎调用次数仍是零。
5. 单独验证回滚。参考 [test_failure_registering_event_rolls_back_task_and_step](../tests/api/test_task_board.py)，在提交任务**之后**给临时库设置拒绝新增事件的触发器。此时领取失败，重读三张表验证没有半份结果。

在 `agent-workflow/` 下，第一条命令验证任务提交、表约束和状态机，第二条验证初始化、候选查询和并发领取。

```sh
../.venv/bin/python -m unittest tests.api.test_task_board tests.workflow.test_workflow_schema tests.workflow.test_workflow_state -v
../.venv/bin/python -m unittest tests.workflow.test_workflow_lease -v
```

**领取练习完成的标志**是能解释两件事。两个人为什么都看得见同一张卡，却只有一人能持有未到期的租约？当 A 崩溃、B 接管后，为什么 A 再回来也写不进去？第一问靠领取事务，第二问还需要 `finish` 检查票据。下一步回到 [`_claim_one`](../src/agent_workflow/workflow/scheduling/runner.py) 的成功分支，重读快照，核对票据并返回 `ClaimedStep`。在 `run_once` 看清 `work` 里的数据，再按[手写顺序](python-agent-plan.md#worker-path)继续。
