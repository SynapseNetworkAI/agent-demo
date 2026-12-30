# 用 Python 手写一个能恢复任务的研发 Agent

[项目首页](../../local-harness/README.md) · [先跑完整案例](python-agent/replay.md) · [第一天](python-agent/01-runtime.md) · [第二天](python-agent/02-workflow.md) · [第三天](python-agent/03-delivery.md) · [第四天](python-agent/04-evaluation.md)

**13.1～13.5 已完成。** [单任务成本报告](metering.md)已串起 SDK 回执、计价、SQLite 保存和看板展示。下一步是 13.6，记录每次执行使用的版本。

## 14 道题进度

完成标记对应仓库中已经接通的功能。口述、故障推演和未完成的扩展练习单列，代码通过测试不能代替个人复盘。

| 学习日 | 题目 | 工程进度 | 对照证据和下一次练习 |
| --- | --- | --- | --- |
| [第一天](python-agent/01-runtime.md) | 01 Token 预算 | ✅ 已实现 | [上下文策略测试](../../local-harness/tests/context/test_context_strategy.py)，解释工具定义为什么只扣一次 |
| 第一天 | 02 按轮裁剪 | ✅ 已实现 | [窗口](../../local-harness/src/agent_harness/context/window.py)，画出工具请求与结果的分界 |
| 第一天 | 03 工具循环 | ✅ 已实现 | [模型循环测试](../../local-harness/tests/models/test_deepseek_loop.py)，解释最后一步拒绝工具调用 |
| 第一天 | 04 增量摘要 | ✅ 已实现 | [摘要测试](../../local-harness/tests/context/summary/test_summary_strategy.py)，复现摘要超时保留检查点 |
| [第二天](python-agent/02-workflow.md) | 05 状态机 | ✅ 已实现 | [状态测试](../tests/workflow/test_workflow_state.py)，举一个非法迁移 |
| 第二天 | 06 领取与恢复 | ✅ 已实现 | [恢复测试](../tests/workflow/test_worker_recovery.py)，区分重新领取、重做与采纳 |
| 第二天 | 07 授权与 Outbox | ✅ 自动授权主流程已接通 | [验收事务](../src/agent_workflow/workflow/persistence/completion.py)和[工作流事件](../sql/schema.sql)。人工审批竞争、独立消费者去重留作扩展 |
| [第三天](python-agent/03-delivery.md) | 08 恢复前核对 | 🟡 待补 | [重试测试](../tests/api/test_manual_retry.py)已覆盖旧版本和重复请求，补工作区归属冲突时启动次数为零 |
| 第三天 | 09 事件归并 | 🟡 待补 | [前端时间线](../../agent-workflow-web/src/data.ts)已有分页与连续性检查，补 `1,1,3,2` 的去重、补拉和冲突 |
| 第三天 | 10 工具与隔离 | ✅ 主流程已实现 | [工作区](../src/agent_workflow/adapters/workspace.py)限制仓库、分支和改动范围，平台沙箱测试需另行启用 |
| 第三天 | 11 PR 幂等 | ✅ 已实现 | [交付测试](../tests/workflow/test_automated_delivery.py)，模拟丢失响应后只查询原操作 |
| [第四天](python-agent/04-evaluation.md) | 12 独立验收 | ✅ 已实现，待复盘 | [报告校验](../src/agent_workflow/workflow/domain/verification.py)，讲清错 SHA、零测试和具体断言失败的区别 |
| 第四天 | **13 Agent 评测与回归** | 🟡 **单任务计量已接通** | [成本报告](metering.md) → 看板展示 → 版本快照 → 真实任务集 → 独立验收 → 配对回归和返工分析 |
| 第四天 | 14 端到端讲解 | 🟡 主流程已接通 | [交付测试](../tests/workflow/test_automated_delivery.py)，独立白板推演正常交付与响应丢失 |

### 下一次学习安排

- [ ] 09:00–09:30 复习第 08、09 题。手算旧请求应被拒绝的条件和每次收取事件后的游标。
- [ ] 09:30–10:30 复盘第 12 题。对照报告、候选和远端提交，找出不能交付的具体证据。
- [ ] 10:30–12:30 跟踪一次 SDK 回执，在任务详情与命令行核对失败尝试、完整度和缺失价目。
- [ ] 14:00–15:00 画第 14 题的两个循环，讲清开发与测试为什么要分会话。
- [ ] 15:00–16:00 注入旧 Worker 接管与草稿响应丢失，核实外部写入次数。
- [ ] 16:00–17:00 按[模拟面试](python-agent/04-evaluation.md)录一次完整讲解，记下三个薄弱点。

## 第 13 题分步计划

13.1～13.5 已有实现和自动化回归。后续完整实验见[第四天的架构图](python-agent/04-evaluation.md)。

- [x] 建立 [metering 包](../src/agent_workflow/metering/)、[公共计量适配器](../../agent-harness/src/agent_harness_sdk/metering/)、[离线表结构](../sql/schema.sql#L177)和[分步测试](../tests/metering/)。
- [x] **13.1** [ModelUsage.validate](../../agent-harness/src/agent_harness_sdk/metering/models.py) 已校验四类互斥 Token、总数、缺失字段、计价结果和东八区日期文本。
- [x] **13.2** [DeepSeek 最终响应与中断采集](deepseek-usage.md)和自研 SDK 整轮用量适配。
- [x] **13.3** 按供应商、模型和事件时间选择价目版本。查不到价格保留已知用量。
- [x] **13.4** 执行日志与模型明细直接关联。已验证并发重放、冲突回滚、补价、失败隔离和任务汇总。
- [x] **13.5** [任务详情](../../agent-workflow-web/docs/ui-design.md)分别展示任务和步骤的用量采集、计价完成度与分币种费用。已验证 [DeepSeek 分时定价与历史补价](metering.md#reprice)，覆盖重复执行、并发与回滚。
- [ ] **13.6** 固化开发、写测试和修复的 Prompt、模型、SDK、技能、验收器和执行策略版本。
- [ ] **13.7** 从真实仓库任务建立带固定基线提交、可重复运行环境和风险边界的评估集。
- [ ] **13.8** 用独立保留用例复核候选提交，阻止零测试、旧报告和擅自修改验收条件的候选通过。
- [ ] **13.9** 同一任务在两个版本分别隔离执行，比较首轮通过率、最终通过率、退化样本和完整费用。
- [ ] **13.10** 单独记录人工修改时长，复盘高频失败，补充回归用例并重跑。

[自研 Harness 的策略对照](../../local-harness/docs/evaluation.md)保留为选修。完成 Workflow 评测后，继续追踪和监控、多 Agent 编排与 MCP、长期记忆与 RAG、分布式 Worker。

<a id="worker-path"></a>

## 按调用顺序复习 Worker

这里的 0～16 是 Worker 调试顺序，与上面的 14 道面试题分开编号。每次只跟一个方法，先预测返回值，再用断点核实。

| 步骤 | 沿着调用栈打开什么 | 做完后能观察到什么 |
| --- | --- | --- |
| 0 | [执行器初始化与健康检查](workflow-harness.md#health) | 先用 `--profile ds_v1 --check` 观察模型列表检查。再通过[离线测试](../tests/workflow/test_health.py)核对失败时没有领取、没有尝试记录。对比新建和恢复会话如何指定同一权限 |
| 1 | [main](workflow-worker.md#debug) | 在前端提交任务。Worker 启动后调用 `run_once("worker-01")`，只处理队列中的一步 |
| 2 | `DefaultWorkflowRunner.run_once` | 阅读[调度结果与异常边界](workflow-worker.md#outcomes)。学会区分 `IDLE`、`CLAIM_CONFLICT`、`LEASE_LOST` 和真正的系统错误 |
| 3 | `_claim_one` | 对比领取前的 `step`、领取后的 `ticket` 和重读后的 `current` |
| 4 | [SQLiteWorkerStore.__init__、next_step](workflow-walkthrough.md#next-step) | 从整个队列选择最早可领取的步骤，测试同任务互斥和租约到期 |
| 5 | [claim 与 transition](workflow-claim.md) | 初次领取后任务为 `EXECUTING`，步骤为 `RUNNING`。回到 `_claim_one`，用 `get` 核对持有人、版本和期限，再组装 `ClaimedStep` |
| 6 | [`_process` 分派与分组测试](workflow-process.md) | 先按 `StepKind` 选择 `_execute` 或 `_verify`，再单独手写提问、执行结果与验收报告的转换 |
| 7 | [HarnessExecutor.execute](../src/agent_workflow/workflow/execution/executor.py) → [HarnessSession.run](../../local-harness/src/agent_harness/harness/session.py) → [engine.run](../../local-harness/src/agent_harness/engine.py) | 按[练习 E](workflow-process.md#harness)先测轮次和 SDK，再测执行器与候选证据 |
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
| 15 | [独立验收](python-agent/04-evaluation.md)与[自动授权](automated-development.md) | 已验证 [AG-3 环境修复与原候选重验](reverification.md)。能区分业务修复、环境重验与交付核对，解释报告如何绑定候选 |
| 16 | [草稿 PR 与故障恢复](python-agent/03-delivery.md) | 模拟远端已创建、本地响应丢失，恢复后先核对已有结果，避免重复创建 |

**自测**　按[逐步自测命令](workflow-worker.md#worker-tests)运行入口测试，再用 [ClaimTests](../tests/workflow/test_workflow_lease.py) 验证并发、接管和回滚。

## 四天计划的练习案例

这份计划沿用 Bitget 高级 AI Agent 工程师研发自动化方向的四天安排。14 道练习串起两个 Python 项目、一张工单和一组可复现的故障。你可以用自己的实现讲清模型如何决策，也能回答进程中断后谁负责恢复、谁能批准写入、怎样证明交付成功。

## 四天只修一个问题

> **DISK-17**　测试仓库规定剩余空间**低于** 20 GiB 才告警。现在恰好剩 20 GiB 也报警。请找出原因，给出最小改动，跑边界测试。验证完成并取得批准后，只创建一份草稿 PR。禁止合并。

这里的 `disk_alert.py` 是**练习仓库**里的虚拟文件。它与本项目已有的 [get_disk_space](../../local-harness/src/agent_harness/tools/system/system_info.py) 分工不同。后者查询容量，练习仓库用容量判断是否报警。全程用固定数字、本地模型替身、临时 SQLite 和模拟 Git 服务，无需修改真实磁盘工具或发布 PR。

| 输入 | 旧版 v0，`free_gib <= 20` | 候选 v1，`free_gib < 20` | 业务验收 |
| --- | --- | --- | --- |
| 19 GiB | 告警 | 告警 | 继续告警 |
| 20 GiB | 告警 | 不告警 | 消除误报 |
| 21 GiB | 不告警 | 不告警 | 保持正常 |

最值得练的是交付瞬间的故障。远端已经建好草稿，本地却收到了超时。重启后直接重跑，用户可能看到两份 PR。四天结束时，要能用同一条执行记录回答“已经做了什么、哪些事实经过核对、下一步允许做什么”。

## 一张图串起两个循环

图中展示自研 SDK 的内层循环，以及工作流的开发、测试、修复和草稿交付。实际使用 `ds_v1` 时由官方 SDK 执行内层，自研 `local_v1` 当前没有文件编辑工具。并发细节见[第 06 题](workflow-recovery.md#recovery)。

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
    Submit -->|成功| Next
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
    Commit -->|成功登记提交| Next{"本步是首次开发吗"}
    Next -->|是| Tests["入队 WRITE_TESTS，测试 Agent 使用独立会话"]
    Tests --> Q
    Next -->|写测试或修复完成| V{"独立验收最终候选"}
    V -->|确认失败且有修复额度| Repair["入队 REPAIR"]
    Repair --> Q
    V -->|证据不足且仍可重验| V
    V -->|额度耗尽或无法核实| X["暂停或受阻"]
    V -->|通过| H["同一事务写报告、自动授权、交付意图和 DELIVER 步骤"]
    H --> O["领取交付，复核版本与租约，推送分支并创建草稿"]
    O --> R{"核对远端版本和草稿编号"}
    R -->|匹配| Z["READY · 可供评审"]
    R -->|响应丢失| Unknown["UNKNOWN · 只核对原操作"]
    Unknown -->|有界查询| R
    R -->|版本冲突或核对耗尽| X
```

**内层结束的信号是 `Answer`，外层完成的证据是当前版本的验收报告、对应审批和核对过的草稿。** 恢复外层交付步骤时，已经拿到候选与证据就不需要再次调用模型。真正控制写入的程序只接受受信任的状态和输入。

## 四天安排

| 学习日 | 复盘主题 | 合上代码后要能回答 |
| --- | --- | --- |
| [第一天](python-agent/01-runtime.md) | 01～04 Agent Loop 与上下文 | 两轮输入如何裁剪、压缩和保存？ |
| [第二天](python-agent/02-workflow.md) | 05～07 状态机与可靠执行 | 旧 Worker 恢复时，哪道检查能拒绝它的提交？ |
| [第三天](python-agent/03-delivery.md) | 08～11 恢复与安全交付 | 远端查不到和远端查询失败有何区别？ |
| [第四天](python-agent/04-evaluation.md) | 12～14 验收、评测与讲解 | 正确停止率下降但成功率上升，下一步查哪道题？ |

**只有 90 分钟时**，用 15 分钟从执行记录找一次 SDK 输入，30 分钟复盘采集与计价，25 分钟跟踪并发重放与回滚，20 分钟解释费用未知、部分已知和完整估算的区别。

## 现有代码从哪里接上去

| 边界 | 仓库当前已有 | 接下来自己写 |
| --- | --- | --- |
| 入口和模型 | [run_from_config 与 run](../../local-harness/src/agent_harness/engine.py)、[Model 协议](../../local-harness/src/agent_harness/contracts.py)、[适配器工厂](../../local-harness/src/agent_harness/models/factory.py)、[DeepSeek](../../local-harness/src/agent_harness/models/deepseek.py) | 在外层调用 `run()`，注入本阶段允许的工具和模型。OpenAI 调用仍是独立练习 |
| 工具 | [ToolRegistry](../../local-harness/src/agent_harness/tools/registry.py) 向模型提供 schemas，向引擎提供函数 | 给练习仓库增加受限读取和提出候选两个工具。交付写入交给外层 |
| 会话和上下文 | [SessionManager](../../local-harness/src/agent_harness/session/manager.py)、[ContextManager](../../local-harness/src/agent_harness/context/manager.py)、[增量摘要](../../local-harness/src/agent_harness/context/summary/strategy.py) | 直接复用。当前轮过长、工具结果分页和长期记忆可等主线跑通后再做 |
| 任务和验收 | [工作流库](../sql/schema.sql) 与 [会话库](../../local-harness/sql/schema.sql) 分开管理 | 跟踪真实候选 SHA 和报告，复习第 12 题 |
| 后台执行 | [领取与并发测试](workflow-claim.md) · [Worker 调试指南](workflow-worker.md) | 沿[调用链](#worker-path)复盘失租与恢复 |
| 任务评测 | [计量框架](metering.md)与[执行日志](execution-journal.md) | 在 Workflow 统计失败和重试，按版本比较同一组独立验收结果 |

```text
agent-demo/
├── agent-harness/{config,sql,data,infra}/   引擎配置、会话库与命令行
├── agent-workflow/{config,sql,infra}/       运行数据默认写入 ~/.agent_workflow/data/
├── agent-harness/src/agent_harness/         自研循环、SDK、会话、上下文与工具
├── agent-workflow/src/agent_workflow/       API、配置、适配器、Worker 与任务仓储
├── agent-harness/tests/                    SDK 测试与 evaluation/ 评测练习
└── agent-workflow/tests/                   工作流练习和 SDK 接入练习 E3
```

### 这几个 ID 各自负责什么

| 字段 | 示例 | 什么时候变化 |
| --- | --- | --- |
| `session_id` | `study-17` | Workflow 独占的任务追踪编号 |
| `external_session_id` | `sdk-90` | SDK 返回的会话编号。各执行步骤用自己的 `sdk_session_id` 核对历史 |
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

**下一步**　[13.6 记录提示词与执行配置版本](next-steps.md)。
