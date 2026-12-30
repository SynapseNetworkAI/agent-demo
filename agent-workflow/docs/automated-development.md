# 从一张工单到一条草稿 PR

[项目首页](../README.md) · [单步调试](workflow-worker.md) · [执行日志与重试](execution-journal.md) · [本地 Git 实验](git-workspace-lab.md) · [看板](../../agent-workflow-web/docs/features.md)

提交一张卡片，Worker 完成开发、补测试、独立验收和交付。**只有 GitHub 确认草稿 PR 的版本与通过验收的提交一致，工单才进入 `READY`。** 流程到此结束。合并与部署留给仓库维护者。

## 1. 表单与统一工作目录

项目定位只填完整 Git 地址和目标分支。其他任务字段仍描述需求和验收条件。打开弹窗时，前端通过 `GET /api/tasks/repositories` 读取登记值。表单不接收本机路径、凭据、测试命令或沙箱参数。

在 [application.toml](../config/application.toml) 的已有 `[workflow]` 段配置工作根目录和允许自动交付的仓库。相对路径从 `agent-workflow/` 算起，绝对路径也可用。不同任务使用各自的副本。

```toml
[workflow]
data_root = "~/.agent_workflow/data"
repositories = ["https://github.com/SynapseNetworkAI/agent-demo.git"]
verification_image = "agent-workflow-check:local"
```

- 添加项目时将完整地址追加到 `repositories`，重启 API 和 Worker。当前支持 github.com 的 HTTPS、`git@github.com:组织/仓库.git` 和 SSH URL。地址必须能用本机 Git 凭据访问。应用按小写的组织名与仓库名核对登记范围，下载使用任务中实际选择的协议。
- [仓库输入校验](../src/agent_workflow/workflow/domain/repository.py) 拒绝本机路径、嵌入令牌的 URL、任意主机和非法分支名。分支填 `main`、`master` 或 `release/1.0` 这样的短名。目标分支缺失时，Worker 在首次开发前尝试创建它，需要远端写权限。
- 本机单用户应用仅绑定回环地址。只登记受信任的项目和允许自动推送任务分支、创建草稿的仓库。任务内容与模型按需读取的源码可能发送给模型服务。文件编辑权限、Git 路径过滤和测试沙箱各有边界，无法替代对不受信任仓库的整机隔离。

```text
~/.agent_workflow/data/workspace/
├── repositories/<owner>/<repo>.git/        Git 裸仓库与任务私有引用
├── runs/<session_id>/<步骤和代次>-<随机值>/
│   ├── index                              独立暂存区，仅控制程序使用
│   └── source/                            本次 SDK 的工作目录
└── evidence/<run_id>/<report_id>.json     验收记录与截断后的测试日志
```

### 1.1 目标分支如何创建

目标分支是 PR 最终合入的位置。假设填写 `codex/test01`，远端只有 `main`，首次开发时 Worker 会让远端的 `codex/test01` 指向与 `main` 相同的提交 B。开发和测试改动留在隔离副本，验收通过后才推送到另一个任务分支，例如 `agent/42-1234abcd`。最后创建的草稿 PR 从该任务分支合入 `codex/test01`。

```mermaid
flowchart TD
    A["首次开发，尚未固定基线"] --> B{"查询远端分支成功？"}
    B -->|否| X["停止并记录具体原因"]
    B -->|是| C{"目标分支已存在？"}
    C -->|是| F["拉取真实目标分支，固定本任务的基线"]
    C -->|否| D{"远端有哪些主干分支？"}
    D -->|有 master| M["取回 master 的提交"]
    D -->|只有 main| N["取回 main 的提交"]
    D -->|两者都没有| X
    M --> E{"租约仍有效？"}
    N --> E
    E -->|否| S["停止写入，由当前持有人继续"]
    E -->|是| P["仅在远端目标不存在时创建"]
    P -->|成功| F
    P -->|未确认| R{"回读时目标是否存在？"}
    R -->|是| F
    R -->|否或查询失败| X
    F --> G["创建隔离副本，再调用开发 Agent"]
```

[WorkspaceManager._ensure_target](../src/agent_workflow/adapters/workspace.py) 用本机 Git 查询完整的 `refs/heads/...`。只有查询成功且结果中没有目标分支，才考虑创建。网络、认证或权限问题会单独报错。即便仓库默认分支是 `develop`，也只按 `master → main` 选择来源。

同机 Worker 对仓库缓存加文件锁。跨机器还要依靠 Git 的远端条件写入。命令中的 `--force-with-lease=refs/heads/codex/test01:` 最后一个冒号后故意留空，表示只有远端尚无该引用才能创建。若其他人已抢先创建，即使普通推送能快进也不移动对方分支。重新拉取实际目标后才记录基线。创建分支是发生在模型调用前的独立操作，后续任务失败不会自动删除已创建的分支。

**职责划分**　[Worker](../src/agent_workflow/workflow/scheduling/runner.py) 决定何时执行并在创建前复核租约。[工作区管理器](../src/agent_workflow/adapters/workspace.py) 管理路径、分支、检出和提交。模型负责理解需求、修改实现和编写测试。这样即使模型更换、网络超时或任务接管，分支选择和防覆盖规则仍然一致。模型回答中的分支名与 SHA 不能作为交付凭据。

### 1.2 如何复用缓存

新任务复用对象缓存，仍向远端查询新基线。已有工单的重试和恢复读取固定的 `refs/workflow/<session_id>/base`。目标分支在开发期间被删除或移动时，发布前检查会阻止交付，不能按当前主干重新创建并沿用旧验收结果。缓存和运行时目录要保留到相关任务结束，所有 Worker 需访问同一套数据库和工作根目录。

```mermaid
flowchart TD
    Remote["GitHub 目标分支"] -->|"新任务 fetch"| Cache["按 owner/repo 共享 Git 对象"]
    Cache --> Base["按 session_id 固定基线 B"]
    Base --> Dev["开发副本"]
    Dev --> D["提交 D"]
    D --> Tests["独立测试副本"]
    Tests --> T["提交 T"]
    T --> Verify["干净检出 T 并运行测试"]
    T -->|"失败时从 T 修复"| Fix["修复副本"]
    Fix --> F["提交 F"]
    F --> Again["干净检出 F 并复验"]
```

每次尝试都用单独索引和目录检出指定提交，不需要在开发、写测试和验收之间重复 clone。目录退出时由上下文管理器回收。开发 Agent 不能靠未提交文件把改动传给测试 Agent。只有 Worker 核实的 Git 提交能跨步骤传递。当前不支持带符号链接的仓库。

## 2. 工单、步骤与会话

一张卡的 `run_id` 和逻辑 `session_id` 全程不变。[SQLiteTaskStore.create](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 在一次事务中写入任务、开发步骤和提交事件。HTTP 202 只表示成功入队。Worker 每次 `run_once` 处理一步，`--watch` 持续读取队列。

| 步骤示例 | kind / purpose | 输入与权限 | 完成时留下的证据 |
| --- | --- | --- | --- |
| execute-1 | EXECUTE / DEVELOP | 从 B 开发，不能改测试 | 业务提交 D，记录 CODE_READY |
| execute-2 | EXECUTE / WRITE_TESTS | 从 D 只新增 `test_*.py` | 测试提交 T，记录 PATCH_READY |
| verify-1 | VERIFY | 独立运行 T | SHA、报告、逐项检查和日志 |
| execute-3 | EXECUTE / REPAIR | 从 T 读取失败检查，保留全部测试 | 修复提交 F，父提交为 T |
| verify-2 | VERIFY | 独立运行 F | 绑定 F 的新报告 |
| deliver-1 | DELIVER | 只发布通过验收的版本 | 唯一 operation_id、PR 号和链接 |
| reconcile-1 | RECONCILE | 仅在写入结果不明确时读取原操作 | 核对结果，不再发送创建请求 |

开发、测试和修复共用 [AgentExecutor](../src/agent_workflow/workflow/execution/contracts.py) 协议以及同一个执行配置，使用各自的 SDK 会话。每次成功的会话号留在 `workflow_agent_turns.sdk_session_id`。进入写测试或修复前，清空工单上当前的 `external_session_id`。此后通过文件、提交与报告交接，避免让测试 Agent 直接沿用开发者的判断。技术重试仍属于原步骤。

```mermaid
flowchart TD
    A["PENDING · 等待领取"] --> B["EXECUTING · 开发"]
    B -->|"CODE_READY"| C["EXECUTING · 写测试"]
    C -->|"PATCH_READY"| D["VERIFYING · 独立验收"]
    D -->|"FAIL 且有修复次数"| E["EXECUTING · 修复业务代码"]
    E -->|"PATCH_READY"| D
    D -->|"证据不足且未耗尽次数"| W["延后重验同一 SHA"]
    W --> D
    D -->|"验收失败或证据不足且预算耗尽"| X["BLOCKED · 失败"]
    X -->|"环境已修复且允许 REVERIFY，原 SHA 新建验收步骤"| D
    B -->|"没有有效提交"| X
    C -->|"越权或无测试提交"| X
    D -->|"PASS"| G["DELIVERING · 发布分支并创建草稿"]
    G -->|"回执不明确"| R["UNKNOWN · 只读核对原操作"]
    G -->|"基线或分支冲突"| X
    R -->|"冲突或核对耗尽"| X
    R -->|"远端一致"| Z["READY · 已完成"]
    G -->|"远端一致"| Z
```

### 计算器示例

用户要求 `add(2, 3)` 返回 5。开发提交 D 误写了减法。测试 Agent 在 T 加入加法断言，独立验收发现结果为 -1。默认允许一次业务修复，因此从包含该断言的 T 生成 F。只有复验 F 通过后才发布 F。若 T 首次即通过，直接发布 T。提交历史中没有额外的报告提交，否则分支顶端将不再是被验收的版本。

## 3. 验收依据和有限重试

[验收器](../src/agent_workflow/adapters/verification.py) 在独立目录按已登记的候选 SHA 运行固定的 Python `unittest` 命令。macOS 使用系统沙箱，其他平台使用只读、无网络的 Docker 容器。测试进程只拿到必要的环境变量，源码只读，允许写入临时目录。每次限制 180 秒。证据文件在仓库之外，需按本机敏感日志管理。

[测试入口](../src/agent_workflow/adapters/unittest_runner.py) 按最近的 `pyproject.toml` 识别子项目，将子项目的 `src` 和项目根加入导入路径。加载失败不计为执行过的测试。任务详情可核对固定基线、候选、检查项和同一候选的历史报告。具体分组规则、失败分类和停止后的恢复路径见[原候选重验](reverification.md)。

| 结果 | 判断依据 | 后续 |
| --- | --- | --- |
| PASS | 进程成功、无失败、实际运行测试且至少运行一条新增测试 | 登记通过报告和交付意图 |
| FAIL | 测试断言失败或明确的程序错误 | 有 `retries_left` 才新建修复步骤并扣一次，否则失败 |
| INCONCLUSIVE | 加载失败、未执行新增测试、环境异常、超时或报告无法解析 | 同一提交限次重验，不消耗代码修复预算。耗尽后可由提交人修复环境并申请重验 |

开发与测试都由模型完成，测试通过仅能证明已运行的断言成立。当前版本适用于依赖已就绪、可离线执行的 Python unittest 项目。没有覆盖 Node、Java、需要外部服务、需要任意子进程或要求复杂多包初始化的测试。不要把整仓测试通过等同于满足每一项自然语言需求。默认登记的本仓库是多包项目，部分集成测试需要回环网络或额外进程，可能在受限环境失败。优先用受信任的小型 Python 仓库试跑。

[状态机](../src/agent_workflow/workflow/domain/state.py) 只决定阶段。[finish](../src/agent_workflow/workflow/persistence/sqlite_worker.py) 和 [finish_stage](../src/agent_workflow/workflow/persistence/completion.py) 在事务中重查票据、报告与版本，释放租约，写入新状态、下一步和时间线。模型调用错误按[执行日志](execution-journal.md)分类。验收环境异常与 PR 核对有各自的步骤上限，默认 3 次，按领取代次退避。模型输出不决定是否重试。

## 4. 为什么不需要 DeliveryPolicy

当前只有一条交付规则。**登记仓库内的候选通过独立验收后，自动创建草稿 PR。** 无需额外的策略类或人工确认。已有的 `workflow_approvals` 仅用作授权凭据。通过报告、`system:verifier` 记录、唯一交付操作和待交付步骤一起提交，复合外键锁定本次报告和 SHA。人工审批接口不参与自动流程。

```mermaid
sequenceDiagram
    participant W as Worker
    participant DB as SQLite
    participant G as Git
    participant H as GitHub
    W->>DB: 确认 PASS 和操作 PENDING
    W->>G: 核对基线，创建任务分支并读回 SHA
    W->>DB: 校验租约与代次，原子取得 SENDING
    alt 本次取得发送资格
        W->>H: 请求创建带 operation_id 的草稿 PR
    else 已经发送过或发生接管
        Note over W,H: 禁止再次创建
    end
    W->>H: 按任务分支和操作标记核对
    alt 仓库、目标基线、来源 SHA 和草稿状态全部一致
        W->>DB: CONFIRMED，保存 PR 号与链接，工单 READY
    else 结果仍然不明
        W->>DB: UNKNOWN，排队只读核对
    else 远端冲突
        W->>DB: BLOCKED，保留错误
    end
```

- 任务分支名由 Worker 生成，例如 `agent/42-1234abcd`。推送要求远端任务分支尚不存在，已有同一 SHA 时可复用。已有不同版本时停止。交付阶段不移动目标分支。
- [GitHubDraftGateway](../src/agent_workflow/adapters/github.py) 使用 `gh api`。收到创建响应后仍回读 PR，要求唯一匹配且处于打开的草稿状态。请求超时进入核对流程。即使进程在登记发送后、发出请求前崩溃，也宁可停止并等待核实，避免重复创建。
- 目标分支发生变化、凭据失效或 GitHub 写入后核对失败时，任务可能已留下远端分支或草稿。查看时间线和原操作，不要直接重复发起新任务。

## 5. 启动和验证

以下命令在 `agent-workflow/` 执行。首次按 [README](../README.md) 同步 Python 依赖。API 与 Worker 读取同一配置，首次离线初始化数据库。改表时先停止相关进程。

```sh
../.venv/bin/python infra/init_db.py
./infra/start.sh worker --check-db
./infra/start.sh api --host 127.0.0.1 --port 8000
```

[启动前端](../../agent-workflow-web/README.md) 后在另一终端准备 Worker。配置 `DEEPSEEK_API_KEY`、Git 认证和 GitHub CLI，确认有读取仓库、推送任务分支与创建 PR 的权限。HTTPS 方式需有 Git 凭据助手，SSH 方式需事先信任 GitHub 主机并完成密钥配置。只有 `ds_v1` 默认配置了可编辑工具，自研 `local_v1` 暂无仓库编辑工具。

```sh
gh auth status --hostname github.com
./infra/start.sh worker --check

# 使用容器验收时预先构建可信镜像，按项目需要在镜像中安装固定依赖
docker build -t agent-workflow-check:local - < infra/verify.Dockerfile

# 真实执行可能产生模型费用，并在已登记仓库推送分支和创建草稿 PR
./infra/start.sh worker --watch
```

只学习时可以先运行离线测试。用例在临时库与临时 Git 仓库中执行，GitHub 使用本地响应，SDK 接本机回放服务，不会产生真实 PR。

```sh
./infra/test.sh --all
# macOS 可以额外验证系统沙箱。其他平台需准备对应 Docker 镜像。
WORKFLOW_SANDBOX_TEST=1 ../.venv/bin/python -m unittest tests.workflow.test_automated_delivery -v
```

建议先调试 [官方 SDK 写入两次隔离副本](../tests/workflow/runtime_lab.py)，再调试 [完整 Git 与 SQLite 流程](../tests/workflow/test_automated_delivery.py)。观察测试失败后修复的父提交，以及创建响应丢失后 POST 次数仍为 1。
