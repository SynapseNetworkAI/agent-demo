# 用 Python 手写一个能恢复任务的研发 Agent

[项目首页](../../agent-harness/README.md) · [先跑完整案例](python-agent/replay.md) · [第一天](python-agent/01-runtime.md) · [第二天](python-agent/02-workflow.md) · [第三天](python-agent/03-delivery.md) · [第四天](python-agent/04-evaluation.md)

**第 06 题的 [Worker 接管与重试](execution-journal.md#adoption) 已接通。** 用[恢复测试](../tests/workflow/test_worker_recovery.py)复盘失租、失败重排、采纳成功。接下来按[学习路线](next-steps.md)实现受控工作区的 `CandidateReader.find`，给真实任务提供独立的候选证据。

<a id="worker-path"></a>

## 按调用顺序手写 Worker

下面的序号表示动手顺序，后面的 14 道题仍按面试知识点编号。第 1～10 步可调试现有代码，第 11 步起按顺序练习。每次只往下走一个方法，先在调用处预测返回值，补完后再回到同一断点核对。

| 步骤 | 沿着调用栈打开什么 | 做完后能观察到什么 |
| --- | --- | --- |
| 0 | [执行器初始化与健康检查](workflow-harness.md#health) | 先用 `--profile ds_v1 --check` 观察模型列表检查。再通过[离线测试](../tests/workflow/test_health.py)核对失败时没有领取、没有尝试记录。对比新建和恢复会话如何指定同一权限 |
| 1 | [main](workflow-worker.md#debug) | 在前端提交任务。Worker 启动后调用 `run_once("worker-01")`，只处理队列中的一步 |
| 2 | `DefaultWorkflowRunner.run_once` | 阅读[调度结果与异常边界](workflow-worker.md#outcomes)。学会区分 `IDLE`、`CLAIM_CONFLICT`、`LEASE_LOST` 和真正的系统错误 |
| 3 | `_claim_one` | 对比领取前的 `step`、领取后的 `ticket` 和重读后的 `current` |
| 4 | [SQLiteWorkerStore.__init__、next_step](workflow-walkthrough.md#next-step) | 从整个队列选择最早可领取的步骤，测试同任务互斥和租约到期 |
| 5 | [claim 与 transition](workflow-claim.md) | 初次领取后任务为 `EXECUTING`，步骤为 `RUNNING`。回到 `_claim_one`，用 `get` 核对持有人、版本和期限，再组装 `ClaimedStep` |
| 6 | [`_process` 分派与分组测试](workflow-process.md) | 先按 `StepKind` 选择 `_execute` 或 `_verify`，再单独手写提问、执行结果与验收报告的转换 |
| 7 | [EngineAgentExecutor.execute](../src/agent_workflow/workflow/execution/executor.py) → [HarnessSession.run](../../agent-harness/src/agent_harness/harness/session.py) → [engine.run](../../agent-harness/src/agent_harness/engine.py) | 按[练习 E](workflow-process.md#harness)先测轮次和 SDK，再测执行器与候选证据 |
| 8 | `store.finish` → `run_once` | `finish` 接受结果后按事件返回 `COMPLETED`、`BLOCKED` 或 `PAUSED`，拒绝旧票据时返回 `LEASE_LOST` |
| 9 | [SQLiteWorkerStore.renew](workflow-recovery.md#renew) | [RenewTests](../tests/workflow/renew_lab.py) 覆盖到期前 1 毫秒、到期瞬间、过时票据、两个连接的竞争和回滚 |
| 10 | [LeaseHeartbeat → run_once](workflow-recovery.md#heartbeat-tests) | 复测 [11 个线程测试与 6 个接入测试](../tests/workflow/heartbeat_lab.py)。异常退出也清理线程，`finish` 必须使用最新票据 |
| 11a | [ExecutionJournal.latest](execution-journal.md#latest) | 仅按工单和步骤查最近的尝试。两条 `LatestTests` 通过，能解释空行与空字段的区别 |
| 11b | [解析 DeepSeek 事件](execution-journal.md#harness-replay) → [统一失败对象](execution-journal.md#failure-evidence) | 能识别中途失败后成功的 429 和终止本轮的 401。模型内部重试不增加 Workflow 尝试数 |
| 11c | [ExecutionJournal.record_failure](execution-journal.md#failure-transaction) | 验证暂停、阻塞、延迟重排、过期票据与事务回滚。能解释为何不扣 `retries_left` |
| 12a | [RecoveryManager.decide](execution-journal.md#decisions) | 用执行凭据和预算区分首次执行、采纳、暂停、阻塞与可重试，无需询问模型 |
| 12b | [RetryPolicy.next_retry_at](execution-journal.md#retry-clock) | 观察 11c 如何按尝试序号计算下次可领取时间，验证整秒边界 |
| 12c | [并发接管](workflow-recovery.md#takeover) → [队列与 Worker 接线](execution-journal.md#retry-queue) | 从 `run_once` 验证重领和成功采纳。恢复旧成功或结果未知时均不重发，技术重试与验收修复分开计数 |
| 13 | `PollingWorker.run_forever` | 已实现串行调度，运行 [PollingWorkerTests](../tests/workflow/test_worker_outcomes.py) 观察停止信号、空闲等待和故障退避 |
| 14 | 受控工作区与 Harness 交接 | 旧调用已停止，旧工作区已隔离，切换后沿用工作流会话和原尝试预算 |
| 15 | [独立验收](python-agent/04-evaluation.md)与[人工审批](python-agent/02-workflow.md#task07) | 验收和批准都指向同一个候选版本，修复后旧批准失效 |
| 16 | [草稿 PR 与故障恢复](python-agent/03-delivery.md) | 模拟远端已创建、本地响应丢失，恢复后先核对已有结果，避免重复创建 |

**自测**　按[逐步自测命令](workflow-worker.md#worker-tests)运行入口测试，再用 [ClaimTests](../tests/workflow/test_workflow_lease.py) 验证并发、接管和回滚。

## 四天计划的练习案例

这份计划沿用 Bitget 高级 AI Agent 工程师研发自动化方向的四天安排。14 道练习串起两个 Python 项目、一张工单和一组可复现的故障。你可以用自己的实现讲清模型如何决策，也能回答进程中断后谁负责恢复、谁能批准写入、怎样证明交付成功。

## 四天只修一个问题

> **DISK-17**　测试仓库规定剩余空间**低于** 20 GiB 才告警。现在恰好剩 20 GiB 也报警。请找出原因，给出最小改动，跑边界测试。验证完成并取得批准后，只创建一份草稿 PR。禁止合并。

这里的 `disk_alert.py` 是**练习仓库**里的虚拟文件。它与本项目已有的 [get_disk_space](../../agent-harness/src/agent_harness/tools/system/system_info.py) 分工不同。后者查询容量，练习仓库用容量判断是否报警。全程用固定数字、本地模型替身、临时 SQLite 和模拟 Git 服务，无需修改真实磁盘工具或发布 PR。

| 输入 | 旧版 v0，`free_gib <= 20` | 候选 v1，`free_gib < 20` | 业务验收 |
| --- | --- | --- | --- |
| 19 GiB | 告警 | 告警 | 继续告警 |
| 20 GiB | 告警 | 不告警 | 消除误报 |
| 21 GiB | 不告警 | 不告警 | 保持正常 |

最值得练的是交付瞬间的故障。远端已经建好草稿，本地却收到了超时。重启后直接重跑，用户可能看到两份 PR。四天结束时，要能用同一条执行记录回答“已经做了什么、哪些事实经过核对、下一步允许做什么”。

## 一张图串起两个循环

下图是目标流程，展示自研 SDK 作为内层循环的情况。当前已接通执行恢复，接管后先核对最近一次尝试。心跳、恢复和延迟重试的并发细节见[第 06 题](workflow-recovery.md#recovery)。

```mermaid
flowchart TD
    U["DISK-17 · 提交任务和验收条件"] --> Q["next_step 查询候选"]
    Init["Worker 初始化执行器"] --> Q
    Q -->|空队列| Idle["IDLE"]
    Q -->|有候选| Ready{"执行器健康或已关闭检查？"}
    Ready -->|否| CheckFailure["抛出 ExecutorUnavailableError，按故障类型退出或退避"]
    Ready -->|是| W["竞争领取已入队的执行步骤"]
    W -->|未领到| Conflict["CLAIM_CONFLICT"]
    W -->|领取并核对成功| Lease["启动心跳"]
    Lease -->|首次领取| Budget{"还有执行尝试预算吗"}
    Lease -->|接管或重试| Recover{"核对上次尝试"}
    Recover -->|已完成且证据匹配| Adopt{"停止心跳，adopt 通过吗"}
    Adopt -->|是| Submit["finish 复核票据并补交候选"]
    Adopt -->|否| Lost
    Submit -->|成功| V
    Submit -->|失租| Lost
    Recover -->|可以安全重做| Budget
    Recover -->|结果不明| Pause["准备暂停"]
    Budget -->|否| Block["准备受阻"]
    Budget -->|是| J["创建或恢复 SDK 会话，复核执行权并登记尝试"]
    J --> K["HarnessSession.run 打开会话和上下文"]
    K --> A
    subgraph inner["已有内层 · engine.run 每次处理一个提问"]
        A["Session 追加 user，生成 turn_id"] --> B["ContextManager.build 选择本次快照"]
        B --> C{"Model.decide"}
        C -->|Call| D["校验步数、调用 ID、工具名和参数"]
        D --> E["执行受控工具，记录请求和结果"]
        E --> B
        C -->|Answer| F["追加最终回答，返回 EngineResult"]
    end
    F --> L["SDK 核对并保存本轮，返回 RunResult"]
    L --> Receipt["核实本步产物，保存回执与会话绑定"]
    Receipt --> N{"查到本步可信候选吗"}
    K -->|调用结果不明| Pause
    K -->|已证实可安全重试且有余额| Retry["准备延迟重试"]
    N -->|否| Block
    N -->|是| Commit["停止心跳，用最新票据复核并提交决定"]
    Pause --> Commit
    Block --> Commit
    Retry --> Commit
    Commit -->|失租| Lost["LEASE_LOST"]
    Commit -->|续租异常| HeartbeatError["LeaseRenewalError"]
    Commit -->|已暂停或受阻| X
    Commit -->|重试已入队，到期后| Q
    Commit -->|已登记候选| V{"独立验收候选 v1"}
    V -->|可修复且仍有修复预算，创建新步骤| Q
    V -->|通过| H{"批准的版本是 v1 吗"}
    V -->|无证据或耗尽预算| X["暂停或交给人"]
    H -->|否| X
    H -->|是| O["持久化交付意图，再请求创建草稿"]
    O --> R{"按操作标识和版本核对远端"}
    R -->|匹配| Z["READY · 可供评审"]
    R -->|响应丢失| Q["UNKNOWN · 恢复后只查询"]
    Q -->|有界核对| R
    R -->|版本冲突或无法确认| X
```

**内层结束的信号是 `Answer`，外层完成的证据是当前版本的验收报告、对应审批和核对过的草稿。** 恢复外层交付步骤时，已经拿到候选与证据就不需要再次调用模型。真正控制写入的程序只接受受信任的状态和输入。

## 四天安排

以下时间按原计划保留，可拆成多个学习晚上。先完成每行的最小成果，时间有余再写扩展题。

| 日程 | 练习 | 当天留下的成果 | 合上代码后要能回答 |
| --- | --- | --- | --- |
| [周四 · 5 小时](python-agent/01-runtime.md) | 01 预算、02 窗口、03 工具循环、04 增量摘要 | 两轮请求记录、一次摘要、一个可复现的故障 | 为什么第二次提问时有 7 条原文，只发 2 条，回答后又保存了 8 条？ |
| [周五 · 5 小时](python-agent/02-workflow.md) | 05 状态机、06 Worker 租约、07 审批事务与 Outbox | 两条日志查询测试、过期写入被拒绝的测试、三组 SDK 事件对照 | 为什么 429 重试成功只留一条尝试，收到 401 却可能仍是 STARTED？ |
| [周六 · 5 小时](python-agent/03-delivery.md) | 08 恢复确认、09 事件归并、10 工具权限、11 草稿核对 | 一个丢失响应后仍然只创建一次的案例 | 远端查不到和远端查询失败有什么区别？ |
| [周日 · 4 小时 45 分钟](python-agent/04-evaluation.md) | 12 独立验收、13 指标、14 全链路编排 | 正常与失败轨迹、评测表、60 分钟模拟面试 | 模型说修好了，为什么你敢让人评审？ |

**只有 90 分钟时**，20 分钟跑回放，20 分钟画第 05 题，20 分钟推演第 06 题的 40 秒，20 分钟讲第 11 题超时核对，10 分钟用第 14 题做口头演示。不要赶着重写全部模块。

## 现有代码从哪里接上去

| 边界 | 仓库当前已有 | 接下来自己写 |
| --- | --- | --- |
| 入口和模型 | [run_from_config 与 run](../../agent-harness/src/agent_harness/engine.py)、[Model 协议](../../agent-harness/src/agent_harness/contracts.py)、[适配器工厂](../../agent-harness/src/agent_harness/models/factory.py)、[DeepSeek](../../agent-harness/src/agent_harness/models/deepseek.py) | 在外层调用 `run()`，注入本阶段允许的工具和模型。OpenAI 调用仍是独立练习 |
| 工具 | [ToolRegistry](../../agent-harness/src/agent_harness/tools/registry.py) 向模型提供 schemas，向引擎提供函数 | 给练习仓库增加受限读取和提出候选两个工具。交付写入交给外层 |
| 会话和上下文 | [SessionManager](../../agent-harness/src/agent_harness/session/manager.py)、[ContextManager](../../agent-harness/src/agent_harness/context/manager.py)、[增量摘要](../../agent-harness/src/agent_harness/context/summary/strategy.py) | 直接复用。当前轮过长、工具结果分页和长期记忆可等主线跑通后再做 |
| 任务和验收 | [工作流八表](../sql/schema.sql) 与 [会话三表](../../agent-harness/sql/schema.sql) 分库管理 | 从[看板接入指南](fastapi-workflow.md)理解任务、会话、步骤与审批的关系，业务实现留作练习 |
| 后台执行 | [领取与并发测试](workflow-claim.md) · [Worker 手写指南](workflow-worker.md) | 从 `main → run_once → _claim_one` 进入仓储，沿[手写顺序](#worker-path)逐步接通执行与交付 |

第 05 题已有[枚举状态机](../src/agent_workflow/workflow/domain/state.py)和[单元测试](../tests/workflow/test_workflow_state.py)。后续模块按需创建，每次选一个失败用例，再实现一个最小方法。用 Python 标准库的 `dataclasses`、`enum`、`sqlite3`、`unittest.mock` 和 `tempfile` 即可。

```text
agent-demo/
├── agent-harness/{config,sql,data,infra}/   引擎配置、会话库与命令行
├── agent-workflow/{config,sql,data,infra}/  工作流配置、任务库与服务脚本
├── agent-harness/src/agent_harness/         自研循环、SDK、会话、上下文与工具
├── agent-workflow/src/agent_workflow/       API、配置、适配器、Worker 与任务仓储
├── agent-harness/tests/                    自研 SDK 练习 E1 和 E2
└── agent-workflow/tests/                   工作流练习和 SDK 接入练习 E3
```

### 这几个 ID 各自负责什么

| 字段 | 示例 | 什么时候变化 |
| --- | --- | --- |
| `session_id` | `study-17` | Workflow 独占的任务追踪编号 |
| `external_session_id` | `sdk-90` | SDK 首轮成功后绑定，跨步骤复用对话 |
| `turn_id` | `t1`、`t2` | 每次进入 `run()` 新建。一次提问可有多次模型决策 |
| `call_id` | `read-1`、`patch-1` | 关联某次助手工具请求与对应结果。重跑模型可能换 ID |
| `position` / `stop` | `0…7` / `6` | 前者是原始消息顺序，后者是摘要尚未覆盖的第一条位置 |
| `run_id` / `step_id` | `17` / `deliver-1` | 前者标识工作流实例，后者标识其中一个逻辑步骤。进程重启沿用 |
| `epoch` | `7 → 8` | 某一步的执行权转移后递增，用来拒绝旧执行者回写 |
| `operation_id` | `op-17` | 同一次业务写入的核对沿用，换候选版本要重新授权 |

### 三种“记住了”要分清

- **消息记录**回答用户和 Agent 说了什么。当前实现只在正常提交后保证整轮可恢复。
- **摘要检查点**回答模型下次需要重读哪些原文。`stop=6` 无法证明远端已经收到草稿。
- **工作流记录**回答任务进展和外部操作的已知结果。它应能单独驱动恢复，即使这次没有生成最终回答。

## 开始前跑一次基线

从仓库根目录进入子项目。已有可用 `.venv` 时跳过同步。首次同步依赖可能需要网络。

```sh
cd agent-workflow
uv sync --locked --all-packages --all-extras
PYTHONPATH=src ../.venv/bin/python -B -m unittest discover -s tests -q
```

全量命令也会运行第 05 题的状态机测试。按[第二天的顺序](python-agent/02-workflow.md#task05)对照状态图，先验证领取、验收失败和交付结果未知三条路径，再开始第 06 题的事务练习。

**下一步**　按 [PyCharm 调试指南](workflow-worker.md#debug) 跑一轮，解释为什么看到了 `execute-1` 却没进入引擎。要复习前四题时再打开[完整回放](python-agent/replay.md)。
