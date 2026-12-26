# 从一张工单到一条草稿 PR

[项目首页](../README.md) · [动手实验](git-workspace-lab.md) · [实现顺序](next-steps.md) · [看板分组](../../agent-web/docs/features.md)

**目标**　用户提交一次需求。开发 Agent 修改代码，测试 Agent 补充测试，独立验收器运行检查。失败时按预算修复。验收通过且授权有效时，交付程序推送已验证的提交、创建草稿 PR、核对远端结果，把链接写回原工单。流程到草稿 PR 为止，合并和部署另行授权。

**进度**　这是目标架构。当前代码能在拿到合规候选后，原子地完成 `execute-1` 并创建 `verify-1`。默认启动方式尚未准备 Git 仓库、生成候选或领取验收步骤。下文的新字段、组件和自动授权都是设计建议。

## 1. 用一个例子理解整个流程

假设工单 AG-42 要实现计算器，验收条件是加法正确、除零时返回约定错误。目标分支用 `main` 举例。本仓库的本地 `origin/HEAD` 指向 `origin/main`。另一项目如果使用 `master`，就将经授权的 `target_branch` 设为 `master`。同一条链路无需分两套实现。

| 时刻 | 谁在做 | 从哪个版本开始 | 产生什么 | 下一步 |
| --- | --- | --- | --- | --- |
| 1 | 工作区管理器 | 远端目标分支 | 基线提交 B，任务源分支名 `agent/42` | 开发 |
| 2 | 开发 Agent | B | D，增加计算器实现 | 写测试 |
| 3 | 测试 Agent | D | T，仅增加边界测试，父提交为 D | 验收 T |
| 4 | 独立验收器 | 干净的 T | 报告 R1，除零测试失败 | 消耗一次修复预算 |
| 5 | 开发 Agent | **T**，包含上轮新增测试 | F，修复实现，保留测试 | 验收 F |
| 6 | 独立验收器 | 干净的 F | 报告 R2，必测项全部通过 | 授权检查 |
| 7 | 交付程序 | 已授权的 F 和 R2 | 将 F 推至 `agent/42`，创建目标为 `main` 的草稿 PR | 回读 PR |
| 8 | 交付程序 | 原操作编号和远端数据 | 核对同仓库、分支、提交和草稿状态，保存 PR 编号和链接 | `READY` |

```text
origin/main    B
                \
任务提交链        D ─── T ─── F   ← agent/42 最终只推送这个分支头
                      │     │
                      R1    R2
                     FAIL  PASS
```

B、D、T、F 是为了讲解使用的代号。程序保存完整 Git 提交 SHA。**测试代码也属于交付内容**。即使 D 通过过旧检查，新增测试提交 T 后也必须重新验证 T。报告写入数据库和制品目录，PR 正文引用报告。往项目里追加一份报告再提交会生成新的 SHA，使刚才的验证失效。

如果 T 一次通过，直接以 T 交付。已经有足够测试的任务，可在任务计划中跳过写测试步骤，直接验证 D。计划要求补测试却没有产生合规变更时，要明确报错，不能伪造空提交或直接放行。

## 2. 一个调度器，四类步骤

```mermaid
flowchart TD
    A["FastAPI 受理工单，冻结仓库和目标分支"] --> B["Worker 领取开发步骤，固定 base_sha"]
    B --> C["EXECUTE · 开发 Agent 产生提交 D"]
    C --> Q{"计划要求补测试吗"}
    Q -->|是| T["EXECUTE · 测试 Agent 从 D 产生 T"]
    Q -->|否| V
    T --> V["VERIFY · 干净目录运行必测项"]
    V --> K{"报告结论"}
    K -->|FAIL| R{"还有修复次数吗"}
    R -->|有| F["EXECUTE · 基于失败版本修复，保留测试"]
    F --> V
    R -->|没有| X["BLOCKED · 失败"]
    K -->|INCONCLUSIVE| I{"环境可安全重试且未超限吗"}
    I -->|是| V
    I -->|否| X
    K -->|PASS| G{"交付授权"}
    G -->|预授权命中| D["DELIVER · 按原操作进度推送和创建草稿 PR"]
    G -->|需确认| H["WAITING_APPROVAL · 等待人工决定"]
    H -->|批准同一份提交和报告| D
    H -->|拒绝| J["CANCELLED"]
    G -->|策略禁止| X
    D -->|回读 PR 一致| Z["READY · 看板显示 PR 链接"]
    D -->|写入结果不确定| U["UNKNOWN · RECONCILE 核对原操作"]
    U -->|仅推送成功且从未请求建 PR| D
    U -->|回读 PR 一致| Z
    U -->|冲突或核对次数耗尽| X
    D -->|明确不可恢复| X
```

保留现有 `StepKind`。给 `EXECUTE` 增加用途 `DEVELOP`、`WRITE_TESTS`、`REPAIR`，由步骤计划选角色、提示词和允许修改的路径。同样是写代码，复用同一套模型调用、心跳、日志和接管机制。验收与交付各自使用确定的检查程序和凭据。

| 步骤 | 处理者 | 允许的动作 | 明确禁止 |
| --- | --- | --- | --- |
| `EXECUTE / DEVELOP` | 开发 Agent | 按约定修改源码，在当前目录自测 | 访问交付令牌、推送远端、批准自己 |
| `EXECUTE / WRITE_TESTS` | 测试 Agent | 阅读需求和 D 的差异，在批准的测试路径新增测试 | 修改业务实现、删除或削弱已有检查、改 CI 与测试入口 |
| `EXECUTE / REPAIR` | 开发 Agent | 读取当前失败报告，从失败提交继续修复 | 丢弃新增测试、用跳过测试换取成功 |
| `VERIFY` | 独立 `Verifier` | 对固定 SHA 跑受控命令，收集退出码和逐项证据 | 在工作树里修代码、把 Agent 的文字判断当成通过 |
| `DELIVER` | 受限 Git 发布器与 `DraftGateway` | 校验授权，发布指定提交，创建并核对草稿 | 合并、改写别人分支、代用户批准 |
| `RECONCILE` | 交付查询器 | 只读查分支和原 PR | 因超时重新发起创建请求 |

**谁做 Git 提交**　建议由可信的工作区管理器在 Agent 返回后，检查允许的变更并生成本地提交。提交信息记录工单、步骤和角色，方便审阅。开发和测试各有一次独立提交，两者随同一个 PR 交付。开发 Agent 和测试 Agent 都不持有远端写凭据。若未来允许 Agent 自行本地提交，仍需独立验证完整提交链、路径和工作区是否干净。

## 3. 环境管理怎么做

先在 `agent-workflow` 内提供一个 `WorkspaceManager`，沿用 SQLite 和现有 Worker。**每个仓库一份本地 Git 对象缓存，每次尝试一份独立工作目录，每次验收重建干净运行环境**。同机开发和测试之间通过提交 SHA 交接，不依赖开发目录的未提交文件，也不要求测试 Agent 先从远端拉取开发分支。

```mermaid
flowchart LR
    O["远端仓库"] -->|首次初始化和后续 fetch| C["本机受控 Git 缓存"]
    C -->|基线 B| W1["开发工作区"]
    W1 -->|提交 D| C
    C -->|固定 D| W2["测试编写工作区"]
    W2 -->|提交 T| C
    C -->|固定 T| W3["独立验收工作区"]
    W3 --> R["工作区外的测试报告和证据"]
    C -->|已通过且获授权的 SHA| P["交付程序"]
    R --> P
    P -->|任务分支和草稿 PR| O
```

### 3.1 什么时候需要重新 clone

| 场景 | 方案 | 取舍 |
| --- | --- | --- |
| 单机学习项目 | 服务用裸仓库缓存对象，按需创建 Git worktree | 省去重复下载。不同目录有独立文件和索引，但共享仓库对象与部分 Git 元数据 |
| 多台 Worker 主机 | 每台机器维护缓存，从内部受控引用或 Git bundle 获取准确的提交 | 本机未推送的提交在其他机器不可见。先持久化产物，再允许跨机领取 |
| 不可信代码或需要彻底隔离 Git 元数据 | 在独立容器或虚拟机里使用独立副本，或只交付源码快照和受限补丁 | 独立目录不足以限制权限。禁止挂载宿主凭据、数据库和共享 Git 管理目录 |

[Git worktree 文档](https://git-scm.com/docs/git-worktree)说明了多工作树与共享引用。开发和测试从明确的提交创建不同的临时分支。验收用 `--detach` 固定提交。避免两个工作树同时检出同一可写分支，避免在用户当前项目目录里切分支或清理文件。

### 3.2 一次尝试的资源归属

```text
agent-workflow/data/                         # 建议目录，按部署可放到项目之外
├── repositories/agent-demo.git/             # 服务持有的缓存，只允许受控进程操作
├── workspaces/<session_id>/
│   ├── execute-1/epoch-1/                   # 开发，从 B 开始
│   ├── execute-2/epoch-1/                   # 测试编写，从 D 开始
│   ├── verify-1/epoch-1/                    # 独立运行 T
│   ├── execute-3/epoch-1/                   # 修复，从 T 开始
│   └── verify-2/epoch-1/                    # 独立运行 F
├── dsh/<session_id>/<role>/                # 角色运行时数据，与源码分开
└── evidence/<run_id>/<step_id>/<epoch>/    # 验收证据，按权限读取
```

1. **仓库登记**。API 接收别名，后端从可信配置解析仓库地址、允许的目标分支和测试配置。首次建立裸仓库并 fetch 目标分支。用仓库级短锁协调缓存更新。固定远端目标提交为 `base_sha`，在有效票据下首次写入，后续恢复读取同一值。不要从用户输入拼接路径或 shell 命令。
2. **创建目录**。领取步骤并启动心跳后，按 `run_id + step_id + epoch` 分配唯一尝试。开发和测试分别从 `input_sha` 建立私有分支，如 `work/42/execute-2/e1`。逻辑交付分支 `agent/42` 只由发布器更新。重复领取获得新代次，绝不共用上个 Worker 的可写目录。
3. **隔离运行**。按仓库配置固定 Python、Node 版本和依赖锁。依赖下载缓存可复用，虚拟环境、构建输出、端口、临时数据库要独立。验收进程不继承 Worker 的模型密钥、GitHub 令牌或工作流库。隔离运行不可信代码时只暴露受限源文件和必要输出目录，限制网络、运行时间与资源。工作区要能阻止其中的程序读写其他任务。
4. **保存候选**。可信进程检查所有变更，包括新增文件、删除、改名、符号链接和敏感配置。校验父提交与 `input_sha` 一致、实际差异非空且符合角色限制。把完整 SHA 固定到该次尝试的私有引用，写入受控制品清单。已有分支更新使用预期旧 SHA 进行条件校验，见 [git update-ref](https://git-scm.com/docs/git-update-ref)。Git 与 SQLite 分开提交，崩溃后按原尝试重新核实。
5. **回收**。先确认执行进程已停止，提交已被持久引用，证据已保存，再由管理器移除自己的临时工作树。失租不代表进程已停。未知结果留待核实，禁止清理其他任务、用户工作区和仍被引用的提交。缓存不可用时若本地提交无法重建，应停止恢复。

### 3.3 两个 Agent 的会话

一张工单继续只有一个 `workflow_runs.session_id`。开发与测试使用独立 SDK 会话。开发修复时可以恢复同一开发会话，传入当前 SHA 和失败检查项。测试会话只接收验收标准、受控变更和代码，避免直接沿用开发上下文。即使两者调用同一个模型，也要分开会话和目录。

当前 [DeepSeek 适配器](../src/agent_workflow/adapters/deepseek.py) 按任务建目录，[ExecutionJournal](../src/agent_workflow/workflow/turn_store.py) 只绑定一个 `external_session_id`。接入测试 Agent 前，需把绑定改为按任务、角色和 profile 查询。恢复会话时必须确认 SDK 实际工作目录是本次目录。若 SDK 会固定旧目录，使用隔离环境内稳定的挂载路径，或显式登记新会话并传入受控交接材料。不要让旧会话继续修改前一个目录。

## 4. 怎样接入现有 Worker

[调度入口](../src/agent_workflow/workflow/worker.py)沿用 `run_once`。一次只处理一个步骤，持续推进由已有的 `PollingWorker.run_forever` 负责，后续增加常驻启动选项。当前命令行只调用一次 `run_once`。前端提交后只观察状态，关闭浏览器不影响后端调度。

```mermaid
sequenceDiagram
    participant W as Worker
    participant S as SQLiteWorkerStore
    participant M as WorkspaceManager
    participant A as AgentExecutor
    participant V as Verifier
    participant G as DraftGateway
    W->>S: next_step，按步骤检查依赖，claim
    S-->>W: 有效票据与任务快照
    Note over W,S: 启动心跳，耗时操作在数据库事务外执行
    alt EXECUTE
        W->>M: 从 input_sha 准备本轮目录
        W->>A: 选择开发或测试角色，提交一次业务输入
        A->>M: 校验变更、提交并读取本轮候选
        A-->>W: AgentResult 含 turn_id 和候选
    else VERIFY
        W->>M: 从候选 SHA 准备干净目录
        W->>V: 跑固定检查和新增测试
        V-->>W: 绑定 SHA 的报告
    else DELIVER
        W->>S: 条件登记原操作及发送状态
        W->>G: 核对并推送分支，创建草稿
        G-->>W: 已确认、冲突或结果未知
    else RECONCILE
        W->>G: lookup 原操作
        G-->>W: 回读事实
    end
    Note over W,S: 停止心跳并取最新票据
    W->>S: finish 复核票据，在同一事务内保存结果和下一步骤
    S-->>W: 本步调度结果
```

图中略去空队列、失租与异常分支。已登记的调用中断仍由 [record_failure_outcome](../src/agent_workflow/workflow/turn_store.py) 单独提交。它和 `finish` 只能走一条。模型服务不可用时，应允许纯测试和远端核对继续推进，避免全队列被一次模型预检挡住。

### 4.1 建议的类与方法

| 接口或类 | 现状 | 职责与返回值 |
| --- | --- | --- |
| `WorkspaceManager.prepare(run, step, ticket)` | 新增 | 返回 `Workspace`，包含路径、输入 SHA、私有引用、步骤和代次。首次确定基线后持久化 |
| `WorkspaceManager.commit(workspace, policy)` | 新增 | 限制改动范围，生成本地提交并固化尝试证据。无变更时明确返回无候选 |
| [`CandidateReader.find`](../src/agent_workflow/workflow/executor.py) | 已有协议 | 只读取证，查清这次或被采纳尝试的产物。接管时要传入原尝试标识，不能拿新目录的 HEAD 代替旧回执 |
| [`AgentExecutor.execute`](../src/agent_workflow/workflow/runner.py) | 已有协议 | 增加执行上下文，明确角色、会话、工作区和策略。复用现有 `begin → run → complete`。SDK 返回后先提交并核验，再把 `git:<sha>` 写入回执 |
| [`Verifier.verify`](../src/agent_workflow/workflow/runner.py) | 已有协议 | 注入隔离环境和固定检查计划，返回 `VerificationReport`。运行环境用当前验收步骤的票据，不能用产出候选的开发步骤代次 |
| `DeliveryPolicy.decide(run, candidate, report)` | 新增 | 读取可信授权范围，输出自动授权、等待人工或禁止交付，附审计依据 |
| `BranchPublisher.publish(operation, candidate)` | 新增 | 只发布已授权的确切 SHA。远端已有不同内容时报告冲突 |
| [`DraftGateway.create_draft / lookup`](../src/agent_workflow/workflow/runner.py) | 已有协议 | 创建和核对原草稿。实现时由交付处理器先调用分支发布器，再调用网关 |
| [`SQLiteWorkerStore.finish`](../src/agent_workflow/workflow/sqlite_worker.py) | 目前只处理执行 | 唯一负责提交步骤结果、状态迁移、预算和下一步。不同步骤共用票据检查和事务，按步骤分开校验证据 |

不要把 `commit` 塞进 `find`。现有恢复代码也会调用读取器，读取时产生新提交会破坏幂等性。当前 [`confirm_result`](../src/agent_workflow/workflow/executor.py) 在候选读取结束时通过 `finally` 登记 SDK 已完成的事实。若提交前后崩溃，先按 `invocation_id`、私有引用和完整 SHA 找证据。缺少可信回执时沿用 [中断核实规则](execution-journal.md#adoption)，不要重放不确定的输入。

### 4.2 状态机与步骤计划

以下是对 [state.py](../src/agent_workflow/workflow/state.py) 的**建议扩展**。`transition` 只决定任务阶段。下一步类型、角色、输入提交和预算由纯函数 `plan_next` 根据状态、结果和已冻结的计划生成，存储层一次提交。新事件与用途是设计名。

| 当前阶段和已确认的事实 | 新阶段 | 同一事务内安排的工作 |
| --- | --- | --- |
| `PENDING + CLAIMED` | `EXECUTING` | 首次领取开发步骤 |
| `EXECUTING + CODE_READY`，需要补测试 | `EXECUTING` | 保存 D，新增测试编写步骤，输入 D |
| `EXECUTING + PATCH_READY`，准备验收 | `VERIFYING` | 保存 T、F 或直接验收的 D，创建独立验收步骤 |
| `VERIFYING + TEST_FAILED`，有修复预算 | `EXECUTING` | 保存报告，扣一次修复预算，创建修复步骤，输入失败版本 |
| `VERIFYING + TEST_FAILED`，预算耗尽 | `BLOCKED` | 保留报告和所有候选，停止自动修复 |
| `VERIFYING`，证据不足 | 保持 `VERIFYING` 或进入 `BLOCKED` | 保存 `INCONCLUSIVE`。可恢复时延后重测同一 SHA，否则停止。不得生成通过授权 |
| `VERIFYING + VERIFIED` | `WAITING_APPROVAL` | 保存有效通过报告，按策略检查权限。需要人时释放租约等待 |
| `WAITING_APPROVAL + APPROVED` | `DELIVERING` | 记录合法授权，登记唯一交付意图并排入交付步骤 |
| `WAITING_APPROVAL + REJECTED` | `CANCELLED` | 保留拒绝记录，不推送 |
| `DELIVERING + WRITE_UNCERTAIN` | `UNKNOWN` | 保存具体发送阶段，安排核对原操作 |
| `UNKNOWN + BRANCH_CONFIRMED`，核实只完成推送，尚未请求建 PR | `DELIVERING` | 沿用同一操作编号，从建草稿阶段继续 |
| `DELIVERING / UNKNOWN + REMOTE_CONFIRMED` | `READY` | 保存核对后的 PR 信息 |
| `UNKNOWN + RECONCILIATION_FAILED` | `BLOCKED` | 保存冲突或核对耗尽原因，不再新建 PR |

**自动授权复用现有状态机**。对预先授权的任务，在验收事务中按顺序应用 `VERIFIED` 和 `APPROVED`，各记一条事件。后端写入真实的策略身份、策略版本、报告编号和 SHA。事务提交后看板直接看到 `DELIVERING`。配置缺失时不得默认授权。策略明确禁止、验收基础设施耗尽或交付确定失败时，需要补充相应的阻塞事件及合法迁移测试。

**两种重试分开记账**。短暂故障重领同一 `step_id`，递增 `epoch`，已实际调用时才增加 `attempt_no`。验收确认功能有缺陷才创建新的修复步骤并扣 `retries_left`。修复默认保留已批准的测试，再跑全部检查。若怀疑测试本身错误，保留失败证据交给独立复核，禁止开发 Agent 通过删除断言解决。

## 5. 需要改哪些数据

以[现有 SQL](../sql/schema.sql)为基础，第一版优先复用 8 张业务表。下面是分阶段演进清单，实际改表要同步实体、查询、离线 SQL、数据库预检和测试。运行时不建表。

| 位置 | 建议调整 | 原因 |
| --- | --- | --- |
| `workflow_runs` | 增加 `base_sha` 和执行计划版本。继续使用已登记的 `repository` 和 `target_branch` | 固定开发起点。去掉 [提示词](../src/agent_workflow/workflow/worker.py)里写死的 `master` |
| `workflow_steps` | 增加 `purpose`、`input_sha` 和稳定的步骤顺序。按任务唯一分配顺序，查询按顺序取末步 | 目前从 `execute-1` 拼出 `verify-1`，增加测试步骤后编号不再一一对应。不能依赖同秒时间或字符串排序 |
| `workflow_steps` 重试字段 | 需要验收和核对退避时，扩展 `next_retry_at` 的 SQL 约束，增加非模型步骤的尝试计数 | 现有限制只允许 `EXECUTE` 延迟重排。非模型步骤不应伪造 Agent 调用记录 |
| SDK 会话绑定 | 引入按 `(run_id, role, harness_profile)` 唯一的角色绑定，另约束同一 profile 下外部会话不可串用 | 现有单一 `external_session_id` 不够。统一迁移读写、冲突检查和恢复逻辑，避免双份权威绑定 |
| `workflow_agent_turns` | 保留执行尝试和 `result_ref`，用步骤用途关联角色。纯验收不生成模型轮次 | 同一任务有多次模型调用，仍能区分技术重试与不同步骤 |
| `workflow_candidates` | 复用现有主键和每步骤唯一约束。D、T、F 分别归属三个执行步骤 | 每个提交有独立产出者，当前任务只指向最新有效候选 |
| `workflow_reports` | 保存完整 SHA、必测项、结论、证据引用。制品记录基线、命令、环境版本、退出码和日志摘要 | 同一版本可有多份报告。授权时确认当前有效报告，避免拿已过时的通过报告 |
| `workflow_approvals` | 区分人工与策略授权，保存授权主体和策略版本，保留对通过报告的外键 | 不能伪造人工审批。现有主键每个候选只允许一个决定，变更决策或重新授权需另行设计版本化 |
| `workflow_operations` | 复用 `operation_id` 和 `(run_id,candidate_sha)` 唯一性，增加具体发送阶段 | 推送分支成功、创建 PR 成功是两次不同的远端写入 |
| `workflow_outbox` | 记录阶段、步骤、产物和授权等脱敏事件 | 看板能展示失败在哪一步、重试是否已排队、最后一份报告及 PR 链接 |

不必先建工作区资源表。单机可以按受控目录和原尝试标识定位制品，保存元数据清单并在启动时核对。跨机分配环境、租用容器或做磁盘配额时，再引入独立的资源记录。

## 6. 验收和发布的判定标准

### 6.1 测试 Agent 提交什么

测试 Agent 输出可审阅的测试代码，例如 `tests/test_calculator.py`，必要时附覆盖说明。**正式验证结果由独立运行器提交**。开发 Agent 和测试 Agent 都可以先自测，但它们写在回答里的结论不参与授权。

- 验收器从可信的服务端配置读取必须执行的检查和验收条件映射。运行原有回归测试、测试 Agent 新增的用例和受保护的基准检查。检查配置、启动器和必测清单不能由候选任意替换。
- `PASS` 需要完整 SHA 相符、必测项齐全、确实执行了测试、结论全部通过。无人值守时不能用「命令退出 0 但没有发现测试」或一段模型总结放行。
- `FAIL` 表示可复现的需求或回归缺陷，报告附失败项、预期和实际结果。依赖不可用、测试进程失联、报告损坏或无法客观验证的需求记为 `INCONCLUSIVE`，先核实或重测。
- 用干净检出的提交运行验收，不从开发环境继承未提交文件与缓存。验收后若受测源码被改动，报告不可用于授权。测试原始证据存于受控目录，前端仅看脱敏摘要。

### 6.2 什么时候可以直接创建草稿 PR

任务提交时明确允许的仓库、基线分支、修改范围和交付上限。一般功能在隔离环境内完成、证据齐全、仅创建草稿且符合预授权时，自动继续。变更 CI、权限、敏感配置或触及未授权范围时按规则拒绝或请人确认。审批不等于测试，不能用审批覆盖失败或缺失的报告。合并受保护分支和生产部署不包含在本流程内。

交付前重新核验当前授权和报告绑定，并检查目标分支是否移动。第一版建议基线变化就停止发布，记录原因，重新从新基线生成候选并复验授权。不要在测试后静默 rebase 或 squash。实际创建 PR 前后远端仍可能变化，需要回读确认，不能承诺本地事务锁住远端分支。

```text
计划交付 SHA = 当前候选 SHA = 通过报告 SHA = 授权 SHA
             = 远端任务分支 SHA = PR head SHA
```

1. 在持有有效票据时登记唯一操作，区分 `PUSH_BRANCH` 和 `CREATE_DRAFT`。每次远端写入前先持久化发送阶段和 `SENDING`，再在事务外发送。SQLite 事务无法撤回远端已经接收的请求。
2. 发布器从不可变 SHA 推送到专属源分支。只允许预期的新建或已知归属且当前版本符合预期的更新。分支已有不同内容时停止，禁止无条件强推。Git 支持[显式预期引用值](https://git-scm.com/docs/git-push)。
3. 确认分支指向授权 SHA，按 [GitHub 创建 PR 接口](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request)提交 `head=agent/42`、`base=main`、`draft=true`。正文附工单号、变更摘要、测试摘要和操作标记。操作标记用于核对，不能当作平台提供的幂等保证。
4. 回读仓库、来源仓库及分支、目标分支、实际 head SHA、草稿属性、PR 编号和链接。只在匹配时提交 `REMOTE_CONFIRMED`。看板显示真实链接，绝不自动合并。
5. 推送回执丢失，先查同一分支。确认 SHA 一致且创建请求尚未发出时，恢复同一操作的下一阶段。为这个分支补充 `UNKNOWN → DELIVERING` 的恢复事件，只在能证明从未发送创建请求时使用。创建 PR 回执丢失，按原分支、操作标记和 SHA 查询，包含已关闭的记录。暂时查不到不证明没有创建。多条匹配、已关闭或版本不符时阻塞并说明原因。

### 6.3 Worker 换人后会不会重复提交

| 出错时刻 | 新 Worker 做什么 |
| --- | --- |
| 旧 Worker 失租但仍在写文件 | 新尝试使用新的工作目录。旧进程只能写自己的私有产物。停止旧进程或确认隔离有效后再处理 |
| 已生成提交，SDK 成功回执已落库，`finish` 尚未提交 | 按原尝试校验提交、父提交、角色和 `result_ref`，用现有 `adopt → finish` 补交，按原用途决定下一步 |
| 只有提交，缺少可信的 SDK 完成证据 | 留存现场核实，不把磁盘上任意一个 HEAD 当成功 |
| 两个 Worker 同时提交验收结果 | 事务检查任务版本、候选 SHA、步骤、owner、epoch 和最新租约。仅一方落报告、扣预算和新增下一步 |
| 交付时失租或远端超时 | 已发送操作只允许接管核对。旧票据不能写回任务状态，也不能仅凭租约保证远端只执行一次 |

## 7. 建议的落地顺序

| 阶段 | 修改位置 | 最小验收 |
| --- | --- | --- |
| 1. 本地 Git | 新增工作区管理器，实现 [CandidateReader](../src/agent_workflow/workflow/executor.py) | 先完成[离线实验](git-workspace-lab.md)。新提交有归属，旧分支、旧代次和未提交文件不能冒充产物 |
| 2. 单 Agent 闭环 | [SQLiteWorkerStore](../src/agent_workflow/workflow/sqlite_worker.py)、[Worker._verify](../src/agent_workflow/workflow/worker.py)、[Verifier](../src/agent_workflow/workflow/runner.py) | 首先用仓库已有测试跑通 D → FAIL → 修复 F → PASS。覆盖领取、续租、提交、过期接管、无测试与修复耗尽 |
| 3. 测试 Agent | [状态机](../src/agent_workflow/workflow/state.py)、步骤计划、[执行日志](../src/agent_workflow/workflow/turn_store.py)、角色会话和工作区 | D → T → 验收 T。拒绝测试 Agent 篡改业务代码、错用开发会话或拿 D 的报告发布 T |
| 4. 授权与交付 | [交付协议](../src/agent_workflow/workflow/runner.py)、[审批接口](../src/agent_workflow/api/main.py)、策略和网关 | 未授权零推送。通过后仅发布同一 SHA。模拟推送或建 PR 回执丢失，只核对原操作。再在获准的测试仓库验证真实草稿 |
| 5. 持续调度 | [PollingWorker](../src/agent_workflow/workflow/worker.py)、进程入口与看板 | 一次提交后持续领取，进程重启能恢复，旧 Worker 无法重复发布，最终展示 PR 或明确的停止原因 |

改动 `VERIFY` 时要同步调整 `supported_kinds`、候选 SQL、`claim`、`renew`、`finish` 和启动装配。仅实现 `_verify()` 不能让一个只领取 `EXECUTE` 的 Worker 开始验收。先跑 [VerifyTests](../tests/workflow/process_lab.py) 验证步骤逻辑，再用真实临时 SQLite 验证跨步骤流转。后续每个阶段单独开放，避免只接好前半段就发送真实远端请求。
