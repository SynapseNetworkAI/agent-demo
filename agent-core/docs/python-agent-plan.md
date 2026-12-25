# 用 Python 手写一个能恢复任务的研发 Agent

[项目首页](../readme.md) · [先跑完整案例](python-agent/replay.md) · [第一天](python-agent/01-runtime.md) · [第二天](python-agent/02-workflow.md) · [第三天](python-agent/03-delivery.md) · [第四天](python-agent/04-evaluation.md)

**今天从 [worker.py 的 main](../src/agent_core/workflow/worker.py) 开始。** 按 [PyCharm 六个断点](workflow-worker.md#debug) 跟踪一次真实 SQLite 任务的登记、查询、领取、状态迁移和快照核验。已有任务时直接调度。需要数据时用 `--add`，可指定独立练习库。

<a id="worker-path"></a>

## 按调用顺序手写 Worker

下面的序号表示动手顺序，后面的 14 道题仍按面试知识点编号。每次只往下走一个方法，先在调用处预测返回值，补完后再回到同一断点核对。第 1～5 步可直接调试，第 6 步开始接入执行器。

| 步骤 | 沿着调用栈打开什么 | 做完后能观察到什么 |
| --- | --- | --- |
| 1 | [main](workflow-worker.md#debug) | 用 `--add` 可以先加一张卡。随后统一调用 `run_once("worker-01")` |
| 2 | `DefaultWorkflowRunner.run_once` | `work is None` 时返回 `False`，不会执行或提交 |
| 3 | `_claim_one` | 对比领取前的 `step`、领取后的 `ticket` 和重读后的 `current` |
| 4 | [SQLiteWorkerStore.__init__、next_step](workflow-walkthrough.md#next-step) | 从整个队列选择最早可领取的步骤，测试同任务互斥和租约到期 |
| 5 | [claim 与 transition](workflow-claim.md) | 初次领取后任务为 `EXECUTING`，步骤为 `RUNNING`。回到 `_claim_one`，用 `get` 核对持有人、版本和期限，再组装 `ClaimedStep` |
| 6 | [`_process` 分派与分组测试](workflow-process.md) | 先按 `StepKind` 选择 `_execute` 或 `_verify`，再单独手写提问、执行结果与验收报告的转换 |
| 7 | [EngineAgentExecutor.execute](../src/agent_core/workflow/executor.py) → [AgentHarness.run](../src/agent_core/harness/sdk.py) → [engine.run](../src/agent_core/engine.py) | 按[练习 E](workflow-process.md#harness)先测轮次和 SDK，再测执行器与候选证据 |
| 8 | `store.finish` → `run_once` | 第一次成功记录结果返回 `True`，同一票据重复提交返回 `False` |
| 9 | `PollingWorker.run_forever` | 单轮可靠后才接多轮。空闲会等，收到停止信号能退出 |
| 10 | `renew`、`LeaseHeartbeat`、[接管与恢复](python-agent/03-delivery.md) | 先用可控时钟和双连接测试。过期接管后，旧持有人的提交被拒绝 |
| 11 | [独立验收](python-agent/04-evaluation.md)与[人工审批](python-agent/02-workflow.md#task07) | 验收和批准都指向同一个候选版本，修复后旧批准失效 |
| 12 | [草稿 PR 与故障恢复](python-agent/03-delivery.md) | 模拟远端已创建、本地响应丢失，恢复后先核对已有结果，避免重复创建 |

**自测**　按[逐步自测命令](workflow-worker.md#worker-tests)运行入口测试，再用 [ClaimTests](../tests/workflow/test_workflow_lease.py) 验证并发、接管和回滚。

## 四天计划的练习案例

这份计划沿用 Bitget 高级 AI Agent 工程师研发自动化方向的四天安排。14 道练习共用一个 Python 项目、一张工单和一组可复现的故障。你可以用自己的实现讲清模型如何决策，也能回答进程中断后谁负责恢复、谁能批准写入、怎样证明交付成功。

## 四天只修一个问题

> **DISK-17**　测试仓库规定剩余空间**低于** 20 GiB 才告警。现在恰好剩 20 GiB 也报警。请找出原因，给出最小改动，跑边界测试。验证完成并取得批准后，只创建一份草稿 PR。禁止合并。

这里的 `disk_alert.py` 是**练习仓库**里的虚拟文件。它与本项目已有的 [get_disk_space](../src/agent_core/tools/system/system_info.py) 分工不同。后者查询容量，练习仓库用容量判断是否报警。全程用固定数字、本地模型替身、临时 SQLite 和模拟 Git 服务，无需修改真实磁盘工具或发布 PR。

| 输入 | 旧版 v0，`free_gib <= 20` | 候选 v1，`free_gib < 20` | 业务验收 |
| --- | --- | --- | --- |
| 19 GiB | 告警 | 告警 | 继续告警 |
| 20 GiB | 告警 | 不告警 | 消除误报 |
| 21 GiB | 不告警 | 不告警 | 保持正常 |

最值得练的是交付瞬间的故障。远端已经建好草稿，本地却收到了超时。重启后直接重跑，用户可能看到两份 PR。四天结束时，要能用同一条执行记录回答“已经做了什么、哪些事实经过核对、下一步允许做什么”。

## 一张图串起两个循环

```mermaid
flowchart TD
    U["DISK-17 · 需求和验收条件"] --> W["外层工作流 · 创建任务并领取步骤"]
    W --> J["执行器传入提问和会话号"]
    J --> K["AgentHarness.run 打开会话和上下文"]
    K --> A
    subgraph inner["已有内层 · engine.run 每次处理一个提问"]
        A["Session 追加 user，生成 turn_id"] --> B["ContextManager.build 选择本次快照"]
        B --> C{"Model.decide"}
        C -->|Call| D["校验步数、调用 ID、工具名和参数"]
        D --> E["执行受控工具，记录请求和结果"]
        E --> B
        C -->|Answer| F["追加最终回答，返回文本"]
    end
    F --> L["SDK 核对并保存本轮，返回 HarnessResult"]
    L --> N{"执行器查到本步候选？"}
    N -->|否| X
    N -->|是| V{"独立验收候选 v1"}
    V -->|可修复且仍有预算| W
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
| [周五 · 5 小时](python-agent/02-workflow.md) | 05 状态机、06 Worker 租约、07 审批事务与 Outbox | 重启能继续的任务、过期写入被拒绝的测试 | 会话已经保存，为什么还要任务表？ |
| [周六 · 5 小时](python-agent/03-delivery.md) | 08 恢复确认、09 事件归并、10 工具权限、11 草稿核对 | 一个丢失响应后仍然只创建一次的案例 | 远端查不到和远端查询失败有什么区别？ |
| [周日 · 4 小时 45 分钟](python-agent/04-evaluation.md) | 12 独立验收、13 指标、14 全链路编排 | 正常与失败轨迹、评测表、60 分钟模拟面试 | 模型说修好了，为什么你敢让人评审？ |

**只有 90 分钟时**，20 分钟跑回放，20 分钟画第 05 题，20 分钟推演第 06 题的 40 秒，20 分钟讲第 11 题超时核对，10 分钟用第 14 题做口头演示。不要赶着重写全部模块。

## 现有代码从哪里接上去

| 边界 | 仓库当前已有 | 接下来自己写 |
| --- | --- | --- |
| 入口和模型 | [run_from_config 与 run](../src/agent_core/engine.py)、[Model 协议](../src/agent_core/contracts.py)、[适配器工厂](../src/agent_core/models/factory.py)、[DeepSeek](../src/agent_core/models/deepseek.py) | 在外层调用 `run()`，注入本阶段允许的工具和模型。OpenAI 调用仍是独立练习 |
| 工具 | [ToolRegistry](../src/agent_core/tools/registry.py) 向模型提供 schemas，向引擎提供函数 | 给练习仓库增加受限读取和提出候选两个工具。交付写入交给外层 |
| 会话和上下文 | [SessionManager](../src/agent_core/session/manager.py)、[ContextManager](../src/agent_core/context/manager.py)、[增量摘要](../src/agent_core/context/summary/strategy.py) | 直接复用。当前轮过长、工具结果分页和长期记忆可等主线跑通后再做 |
| 任务和验收 | [SQLite 建表脚本](../sql/schema.sql) 已含会话三表与工作流七表 | 从[看板接入指南](fastapi-workflow.md)理解任务、会话、步骤与审批的关系，业务实现留作练习 |
| 后台执行 | [领取与并发测试](workflow-claim.md) · [Worker 手写指南](workflow-worker.md) | 从 `main → run_once → _claim_one` 进入仓储，沿[手写顺序](#worker-path)逐步接通执行与交付 |

第 05 题已有[枚举状态机](../src/agent_core/workflow/state.py)和[单元测试](../tests/workflow/test_workflow_state.py)。后续模块按需创建，每次选一个失败用例，再实现一个最小方法。用 Python 标准库的 `dataclasses`、`enum`、`sqlite3`、`unittest.mock` 和 `tempfile` 即可。

```text
agent-core/
├── src/agent_core/
│   ├── engine.py                    已有，继续负责单轮 Agent Loop
│   ├── harness/sdk.py               14 · 自研 SDK 接口、结果和手写入口
│   ├── api/                         已定义 FastAPI 路由、请求响应与服务协议
│   ├── workflow/                    已创建，后续按题目补充模块
│   │   ├── entities.py              已定义任务、步骤、候选、证据与交付实体
│   │   ├── state.py                 05 · 状态与事件枚举、单步迁移规则
│   │   ├── store.py                 06、07 · 已定义租约、审批和仓储协议
│   │   ├── sqlite_tasks.py          看板的任务登记与读取已接通
│   │   ├── sqlite_worker.py         06 · 已接入查询和领取，续租与结果提交待写
│   │   ├── worker.py                06、14 · 可调试单轮入口，心跳和常驻轮询待写
│   │   ├── executor.py              14 · 自研 SDK 的工作流适配器骨架
│   │   ├── recovery.py              08、09 · 恢复预检和事件归并
│   │   └── runner.py                14 · 已定义执行、验收和交付协议
│   ├── tools/workspace.py           10 · 受限的练习工作区
│   ├── delivery.py                  11 · 草稿交付与核对
│   └── evaluation.py                12、13 · 核对证据和计算指标
├── sql/schema.sql                   后续练习统一在此维护离线建表语句
└── tests/                           按源码模块分包，每题先写一个会失败的测试
```

### 这几个 ID 各自负责什么

| 字段 | 示例 | 什么时候变化 |
| --- | --- | --- |
| `session_id` | `study-17` | 同一次对话可连续追问，跨多轮保持不变 |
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
cd agent-core
uv sync --locked
PYTHONPATH=src .venv/bin/python -B -m unittest discover -s tests -q
```

全量命令也会运行第 05 题的状态机测试。按[第二天的顺序](python-agent/02-workflow.md#task05)对照状态图，先验证领取、验收失败和交付结果未知三条路径，再开始第 06 题的事务练习。

**下一步**　按 [PyCharm 调试指南](workflow-worker.md#debug) 跑一轮，解释为什么看到了 `execute-1` 却没进入引擎。要复习前四题时再打开[完整回放](python-agent/replay.md)。
