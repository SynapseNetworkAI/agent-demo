# 第 06 题 · 记录每一次 Agent 尝试，恢复中断的步骤

[学习计划](python-agent-plan.md#worker-path) · [心跳与接管](workflow-recovery.md#recovery) · [建表 SQL](../sql/schema.sql) · [回归用例](../tests/workflow/test_execution_journal.py) · [手写练习](../tests/workflow/journal_lab.py)

**一张工单可以有多个步骤，一个执行步骤可以有多次尝试。** 遇到中断时先问“上一次请求有没有可能已经生效”。只有确认失败且安全重做，才需要判断还剩几次机会。

| 进度 | 可以观察到的行为 |
| --- | --- |
| 已可运行 | 新表、离线升级、首次 `begin`、`complete`、原有心跳和 `finish`。两种适配器共用日志。新表能保存多条尝试 |
| 留给你手写 | `latest`、重试时间、恢复判断、异常分类、失败事务、到期重领、第二次登记、采纳旧结果及 Worker 接线 |
| 保护措施 | 当前 `begin` 只登记序号 1，`_process` 接管时仍暂停，带 `next_retry_at` 的步骤暂不领取。现在运行 Worker 不会自动重发，旧异常路径仍可能留下 `STARTED` |

## 1. 先看一张工单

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

一次 `session.run(prompt)` 内即使调用模型 10 次、工具 5 次，仍属一次业务尝试。DeepSeek 首次设置只读权限也算在该次登记内。当前边界是**成功提交 STARTED**。创建或恢复 SDK 会话在它之前，失败时没有调用编号，走步骤级暂停和脱敏诊断，不占用本练习的尝试次数。若要统计 SDK 启动故障，可另记运行日志。

## 2. Worker 怎样串起来

下图是手写目标。先读 [Worker.run_once](../src/agent_workflow/workflow/worker.py)，再沿蓝图找每个事务。所有 SDK、Git 和文件检查都在写事务之外。

```mermaid
flowchart TD
    Q["next_step 选择已到期或普通步骤"] --> L{"claim 成功且快照匹配？"}
    L -->|否| X["退出本轮"]
    L -->|是| H["启动心跳，读取本步骤最新尝试"]
    H --> D{"RecoveryManager.decide"}
    D -->|EXECUTE 或 RETRY| B["短事务 begin 复查并登记 STARTED"]
    B -->|执行权失效或重复| Guard["停止心跳，不重发"]
    B -->|提交成功| Run["事务外调用 SDK"]
    Run -->|可信成功| C["complete 确认回执和会话"]
    C --> G["独立核实本步候选"]
    Run -->|失败或结果不明| F["携带调用编号和脱敏失败证据"]
    D -->|RESTORE| R["读取已核实的旧结果和候选"]
    D -->|PAUSE 或 BLOCK| P["构造暂停或受阻结果"]
    G --> Stop["停止心跳，等待线程退出"]
    F --> Stop
    R --> Stop
    P --> Stop
    Stop --> Valid{"还有最新有效票据？"}
    Valid -->|否| X
    Valid -->|是| Route{"本轮需要提交什么？"}
    Route -->|新失败| Fail["record_failure 原子记录和分流"]
    Route -->|恢复旧成功| Adopt["adopt 复核新票据和旧回执"]
    Adopt -->|采纳成功| Finish["finish 复核并提交"]
    Adopt -->|拒绝| X
    Route -->|正常结果或暂停| Finish
    Fail --> X
    Finish --> X
    Guard --> X
```

`heartbeat.stop()` 等线程退出并返回最后一张票据，**不会额外再续租一次**。从停止心跳到数据库拿到写锁仍有时间差。新方法在取得锁后读取 `clock()`，核对数据库里的最新票据。原有 `finish(now=...)` 由调用方传入时间，后续也可统一成锁内取时，避免锁等待跨过截止点。

### 练习 1 · 一次只查一个步骤

从 [ExecutionJournal.latest](../src/agent_workflow/workflow/turn_store.py) 开始。这里不需要先改 Worker。

1. 用只读事务连接，按 `run_id` 和 `step_id` 同时过滤。不同工单都可能有 `execute-1`。
2. 按 `attempt_no` 降序取首行。按秒存储的 `started_at` 可能相同，`epoch` 又可能跳号。没有记录返回 `None`，数据库异常应向上抛出，不能解释为没有执行过。
3. 参考 [sqlite_tasks._fields](../src/agent_workflow/workflow/sqlite_tasks.py) 的时间转换。把 `status`、非空 `error_code`、`retryable` 分别恢复成枚举和布尔值，再构造 [AgentAttempt](../src/agent_workflow/workflow/entities.py)。类型注解不会替你做转换。
4. 可以把“同一连接查最新一条”单独抽成私有方法。`begin`、`record_failure` 和 `adopt` 拿到写锁后复用它，避免在事务里另开连接读到过时事实。

### 练习 2 · 先写纯决策

打开 [recovery.py](../src/agent_workflow/workflow/recovery.py)。`RecoveryManager.decide` 只决定动作。先在事务外查证，做决定后仍要在写事务中重查关键事实。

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

`RetryPolicy.next_retry_at` 接收刚失败的序号、当前毫秒数和总上限。默认 `max_attempts=3` 含首次，所以至多再发两次。第 1 次失败等待 5 秒，第 2 次等待 30 秒，第 3 次失败返回 `None`。若提高上限，沿用最后一档延迟。默认值是练习参数，可按 SDK 的限制再调。

举例，`now=4001`，等待 5000 毫秒，目标是 9001。`db_time` 会舍掉不足一秒的部分，直接保存会在 9000 提前重试。因此先向上取整到 10000 再转为文本。若目标本来就是 9000，保持 9000。`next_retry_at` 持久化，进程重启后等待仍然有效，Worker 无需占用线程睡眠。

## 3. 练习 3 · 一次失败只提交一次

### 适配器负责区分事实

在 [自研适配器](../src/agent_workflow/workflow/executor.py) 和 [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 的 `begin`、权限命令、`session.run(prompt)`、`complete` 前后设断点。

| 故障位置 | 建议状态和原因 | 允许自动重发 |
| --- | --- | --- |
| 取得调用编号后，能证明业务输入未发出，且故障是暂时的 | FAILED / BEFORE_INPUT | 可申请 |
| 权限被明确拒绝，需要修复配置 | FAILED / PERMISSION_DENIED | 否 |
| SDK 明确拒绝且确认没有产生副作用 | FAILED / SDK_REJECTED | 还需区分暂时和永久错误 |
| 发出后超时或连接断开 | UNKNOWN / TIMEOUT 或 DISCONNECTED | 否 |
| SDK 返回其他会话或未给出可信结果 | UNKNOWN / INVALID_RECEIPT | 否 |
| `complete` 提交后读取 Git 失败 | 保持 COMPLETED，单独核对产物 | 否 |
| 进程直接退出，来不及捕获异常 | 保持 STARTED，交给新持有人核对 | 否 |

实现 [AttemptInterrupted](../src/agent_workflow/workflow/runner.py) 时，携带 `invocation_id` 和 `AttemptFailure`。异常的展示文案只使用脱敏短句，最多 500 字。禁止把原始响应、密钥、栈、本机路径或提示词写入看板。不要仅靠异常类名或字符串决定可否重试。`ExecutionConflict`、失租、登记前异常及已确认成功后的错误单独处理。

`run_once` 先捕获带证据的子类，再处理普通 `ExecutionInterrupted`。临时保存失败事实，在 `finally` 中停止心跳。新日志分支拿到票据后直接返回 `record_failure` 的结果。原有 `finish` 负责成功、暂停和普通受阻。将装配层已经创建的 Journal 注入 Worker，两个 SDK 继续共用一套协议，避免 Worker 解析某个厂商的响应。

### 一笔短事务内同时落四处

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

`STEP_PAUSED` 是时间线事件。当前没有单独的工单暂停枚举，步骤为 `FAILED`，任务保持 `EXECUTING`，不会被普通轮询再次领取。人工查明结果后需要单独的授权恢复入口，复核版本并留存核验事件，再允许重排或采纳。这个入口不在本轮练习内，不能把未知结果直接改成可重试。

## 4. 练习 4 · 让重试重新排队

1. 在 [SQLiteWorkerStore._find_candidate](../src/agent_workflow/workflow/sqlite_worker.py) 中让普通 `PENDING` 和等待已到期的 `PENDING` 都能入选。边界包含等号。`next_step` 读候选、`claim` 写锁内复查共用这段条件。只改前者会让直接传主键的领取绕过等待。
2. 在 `claim` 把状态改为 `RUNNING` 时，同一条更新清空 `next_retry_at`。仍用原 `step_id`，只增加领取代次，保留工单现有的 `EXECUTING` 状态。
3. `begin` 目前把序号固定为 1。改造时在写锁内复查执行权、最近尝试、配置、会话和上限。优先检查是否存在未决或成功凭据。只有新代次、上次明确安全失败、已通过到期领取且还有预算，才能分配下一序号。按连续且不删除的历史分配，若有缺口先暂停查证。
4. 新插入成功后才能实际发送。主键保证每个 `epoch` 至多一条，步骤内序号和全局调用编号也分别唯一。部分唯一索引让同一步至多保留一条 `retryable=0` 的记录。索引无法证明已到时间或仍有余额，这两项交给事务。不要用覆盖写入抹掉上次的错误。
5. 前四步通过后，再替换 `Worker._process` 中仅针对 `EXECUTE` 的接管分支。保留其他步骤的保护。重试重新经过普通队列，不在异常处理里循环调用 `session.run`。

## 5. 练习 5 · 成功后宕机，只补交结果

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

- 先扩展 `complete`，由适配器在能取得可信凭据时传入 `finish_reason` 和 `result_ref`。当前只有会话、轮次、字符数等信息，不能从字符数还原回答。`result_ref` 是可重新读取的受控引用，不能由模型回答指定任意路径。没有可信来源时保留空值并暂停。
- 心跳运行时，在写事务外核验 SDK 会话、调用、结果及同一步骤的真实 Git 提交。已有工单的旧候选不能冒充本次产物。核查只读，不重新运行模型。官方 SDK 或只读环境无法提供证据时走暂停。
- 新持有人停止心跳后，`adopt` 核对新票据与原回执，写入 `adopted_epoch`。`finish` 只额外接收已由本代采纳的对应旧成功凭据，仍检查同一配置、绑定、轮次、候选和当前票据。若两笔事务之间再次崩溃，下一代需重新核验，不能继承上代的批准。
- 若没有 `complete` 就断电，局部事务不能保证外部工具恰好执行一次。旧进程也可能仍在运行。先核实、隔离写入或由工具端按业务操作号去重，单靠 `invocation_id` 和数据库租约无法撤销已发请求。
- `finish` 已提交但调用方没收到响应时，重新读步骤和事件。已结束的步骤不再领取，不能重复创建验收步骤。

## 6. 离线建库、查询与调试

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

# 下面是待手写的 15 个验收用例，按顺序逐组变绿
../.venv/bin/python -m unittest tests.workflow.journal_lab.LatestTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.PolicyTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.FailureTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.RetryQueueTests -v
../.venv/bin/python -m unittest tests.workflow.journal_lab.AdoptionTests -v
```

前两组不依赖 Worker 接线。失败事务组会故意让 outbox 写入报错，要求整批回滚。重试组先验证提前 1 毫秒不可领，再走完 3 次失败。采纳组检查未采纳时 `finish` 拒绝旧成功，采纳后只创建一次验收。组内用时间参数模拟等待，不调用付费模型。最后再跑 `./infra/test.sh` 以及心跳和续租用例，确认原有路径保持正常。
