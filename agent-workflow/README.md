# Agent Workflow

[仓库首页](../README.md) · [任务看板](../agent-workflow-web/README.md) · [公共 SDK](../agent-harness/README.md) · [自研 SDK](../local-harness/README.md) · [自动交付](docs/automated-development.md) · [Worker 调试](docs/workflow-worker.md) · [测试索引](tests/README.md) · [English](#english)

FastAPI 接收任务、查询状态与消息、受理手动重试。Worker 从 SQLite 领取一个步骤，按需调用 Harness，负责 Git 提交、独立验收和 GitHub 交付。**验收通过后自动创建草稿 PR，核对成功即完成。** 维护者决定是否合并。

## 本地运行

下面的命令在 `agent-workflow/` 下执行。四个 Python 包共用仓库根目录的 `.venv`。第一次先同步依赖，再离线建库。数据位置见[统一数据目录](#data-root)。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
../.venv/bin/python infra/init_db.py
./infra/start.sh worker --check-db
./infra/start.sh api
```

[启动脚本](infra/start.sh) 不带参数时也只启动 [FastAPI](http://127.0.0.1:8000/docs)。按[前端说明](../agent-workflow-web/README.md)启动看板。API 采用固定本地身份，只应在回环地址使用。启动服务和提交表单都不会自行启动 Worker。

### 先核对配置

在 [config/application.toml](config/application.toml) 的现有配置段中修改。配置文件放在 `config/` 时，相对路径从该目录的上一级解析。放在其他目录时，从文件所在目录解析。`~` 展开为运行服务的用户主目录。如果 API 和 Worker 使用不同账号，应显式配置同一绝对路径。

| 配置 | 用途 |
| --- | --- |
| `workflow.data_root` | API 与 Worker 共用的数据根目录，默认 `~/.agent_workflow/data`。`--database` 只覆盖本次命令的 SQLite 文件 |
| `workflow.repositories` | 只登记受信任、允许自动交付的完整 GitHub 地址。表单支持 HTTPS、SSH URL 和 `git@github.com:组织/仓库.git`，不接收本机路径 |
| `harness.default_profile` | 新任务默认绑定 `ds_v1`。改默认值只影响后续提交，旧任务仍要用原配置名领取 |
| `harness.profiles.ds_v1` | 官方 DeepSeek Harness。当前模型 `deepseek-flash`，权限 `workspace-write`。省略权限配置时使用只读模式 |
| `harness.profiles.local_v1` | 自研 SDK，使用独立的 [Harness 配置](../local-harness/config/application.toml)。需先初始化会话库并开启 SQLite 自动保存，当前适合对话、工具和会话调试 |
| `harness.profiles.codex_v1` | 可选，配置文件提供注释示例。安装 `--extra codex`，给 `<data_root>/codex` 单独认证，使用账号实际可用的模型名。默认只读，编辑任务需显式指定 `workspace-write` |

[统一执行器](src/agent_workflow/workflow/execution/executor.py)负责调用登记、租约复核和候选核实。[公共 SDK](../agent-harness/docs/architecture.md)负责打开或恢复会话、执行、解析结果、计量与诊断。`[metering]` 通过 `catalog = "deepseek-v1"` 选择[公共价目](../agent-harness/src/agent_harness_sdk/metering/deepseek-v1.toml)，账单继续存入工作流库。

可用 `AGENT_WORKFLOW_CONFIG` 指定外部 TOML，`AGENT_WORKFLOW_PYTHON` 指定解释器绝对路径。更改配置后重启 API 和 Worker。若只运行 `ds_v1`，无需初始化自研 SDK 的会话库，也无需单独启动 DeepSeek 源码工程。

<a id="data-root"></a>

### 统一数据目录

在 [application.toml](config/application.toml) 中设置 `workflow.data_root`。API 和 Worker 共用这个目录，配置变更后重启两个进程。

```toml
[workflow]
data_root = "~/.agent_workflow/data"
```

```text
~/.agent_workflow/data/
├── workflow.sqlite3                 任务、步骤、执行凭据、验收结果和事件
├── workspace/
│   ├── repositories/                Git 裸仓库与任务引用
│   ├── runs/                        每次领取独立的临时工作树
│   └── evidence/                    验收报告与测试证据
└── dsh/<session_id>/                DeepSeek 运行数据和历史会话
```

[配置加载器](src/agent_workflow/config.py) 只解析路径。读取配置不会建库或搬文件。新环境用 `infra/init_db.py` 离线初始化。`--database` 适合检查独立练习库，仍然共用原来的工作区和归档。要隔离整套环境，用 `AGENT_WORKFLOW_CONFIG` 指向另一份配置并设置独立的 `data_root`。自研 `agent-harness` 的会话库仍由它自己管理。

### 日常脚本

| 文件 | 用途 |
| --- | --- |
| [env.sh](infra/env.sh) | 为启动和测试脚本定位 Python 解释器及源码目录 |
| [init_db.py](infra/init_db.py) | 离线创建当前版本的表和索引，刷新字段说明并检查完整性 |
| [start.sh](infra/start.sh) | 启动 API 或 Worker，向对应程序传递命令行参数 |
| [test.sh](infra/test.sh) | 运行默认回归，传 `--all` 时同时运行全部练习 |
| [verify.Dockerfile](infra/verify.Dockerfile) | 构建独立验收环境 |

<a id="verification"></a>

### 真实执行前的准备

1. 在 Worker 环境中设置 `DEEPSEEK_API_KEY`。`ds_v1.model` 要与服务端 `GET /models` 返回的 `data[].id` 精确匹配。`--check` 会检查运行时和模型列表，不发起推理。
2. 确认本机 Git 能以表单所选协议访问和推送仓库，GitHub CLI 已登录且可创建 PR。模型可能接收需求和相关源码，请勿在配置、表单或远端 URL 中写入凭据。
3. [独立验收器](src/agent_workflow/adapters/verification.py)在 macOS 使用系统沙箱。其他平台需要 Docker 和预先构建的受信任镜像，名称必须匹配 `workflow.verification_image`。使用当前配置时执行下列命令。

```sh
# 仅 Docker 验收环境需要
docker build -t agent-workflow-check:local - < infra/verify.Dockerfile
```

在单独终端运行预检。`--check-db` 只检查工作流库，`--check` 只检查执行环境，均不会领取任务。

```sh
./infra/start.sh worker --check-db
./infra/start.sh worker --profile ds_v1 --check
gh auth status --hostname github.com
```

**真实运行会消耗模型额度，并可能写入远端。** 选择一种运行方式。两种方式都按队列顺序领取匹配执行配置的任务。

```sh
# 单次调试，最多执行一步
./infra/start.sh worker --profile ds_v1

# 持续轮询，直至 Ctrl+C 或不可恢复的错误
./infra/start.sh worker --profile ds_v1 --watch
```

## 按功能查找工作流代码

[worker.py](src/agent_workflow/workflow/worker.py) 是命令行和 PyCharm 的入口，负责解析参数、数据库预检、装配依赖和关闭执行器。直接运行文件或在 PyCharm 中用脚本模式启动时，参数留空会持续轮询。`python -m agent_workflow.workflow.worker` 与 `./infra/start.sh worker` 默认只执行一步，追加 `--watch` 才持续轮询。显式传入 `--check-db` 只检查数据库。

| 想看什么 | 代码入口 |
| --- | --- |
| 哪些状态允许迁移，什么情况可以重试 | `domain/` 下的 [实体](src/agent_workflow/workflow/domain/entities.py)、[状态机](src/agent_workflow/workflow/domain/state.py)、[恢复决策](src/agent_workflow/workflow/domain/recovery.py)、[验收规则](src/agent_workflow/workflow/domain/verification.py) 和 [仓储协议](src/agent_workflow/workflow/domain/store.py) |
| Worker 何时领取、续租、提交 | `scheduling/` 下的 [轮询](src/agent_workflow/workflow/scheduling/polling.py)、[单步调度](src/agent_workflow/workflow/scheduling/runner.py) 和 [心跳](src/agent_workflow/workflow/scheduling/heartbeat.py) |
| 如何对接 Agent 和检查服务 | `execution/` 下的 [协议和结果](src/agent_workflow/workflow/execution/contracts.py)、[执行器](src/agent_workflow/workflow/execution/executor.py) 和 [健康检查](src/agent_workflow/workflow/execution/health.py)。DeepSeek、Git、测试环境和 GitHub 的具体调用在 [adapters](src/agent_workflow/adapters/) |
| 数据在哪个事务里变化 | `persistence/` 下的 [任务读写](src/agent_workflow/workflow/persistence/sqlite_tasks.py)、[领取与续租](src/agent_workflow/workflow/persistence/sqlite_worker.py)、[执行日志](src/agent_workflow/workflow/persistence/turn_store.py) 和 [阶段提交](src/agent_workflow/workflow/persistence/completion.py) |

```mermaid
flowchart TD
    API["FastAPI 提交任务"] --> DB[("workflow.sqlite3")]
    CLI["worker.main 装配依赖"] -->|单次| RUN["scheduling.runner.run_once"]
    CLI -->|--watch| POLL["scheduling.polling"]
    POLL --> RUN
    RUN -->|查找、领取、提交| STORE["persistence.sqlite_worker"]
    RUN -->|执行期间续租| HB["scheduling.heartbeat"]
    HB --> STORE
    RUN -->|判断是否能重试| REC["domain.recovery"]
    RUN -->|执行、验收、交付| EXEC["execution.contracts + adapters"]
    EXEC -->|记录 Agent 调用| JOURNAL["persistence.turn_store"]
    STORE -->|核对状态变化| STATE["domain.state.transition"]
    STORE --> DB
    JOURNAL --> DB
```

调试单个任务时，从 `worker.main` 步入 `DefaultWorkflowRunner.run_once`，再跟到 `_claim_one → _process → finish`。持续轮询只在外面多一层 `PollingWorker.run_forever`。状态机仍可从 `agent_workflow.workflow` 直接导入。

## 按一次任务追踪执行

假设开发后第一次验收未通过，修复后通过。下表中的每一行都需要 Worker 单独领取。成功路径若首次验收就通过，会跳过第 4、5 行。

| 步骤 | 负责方 | 本步产出与下一步 |
| --- | --- | --- |
| `execute-1 · DEVELOP` | 开发 Agent | 修改业务代码，Worker 检查范围并提交，排队写测试 |
| `execute-2 · WRITE_TESTS` | 测试 Agent | 基于开发提交，只新增 `test_*.py`，生成候选提交 |
| `verify-1 · VERIFY` | 独立验收器 | 从候选 SHA 重新检出、运行 `unittest`，写入与该 SHA 绑定的报告 |
| `execute-3 · REPAIR` | 修复 Agent | 根据失败检查项修改业务代码，保留测试，生成新候选 |
| `verify-2 · VERIFY` | 独立验收器 | 重新执行测试。通过后直接登记交付操作 |
| `deliver-1 · DELIVER` | GitHub 网关 | 推送已验证的提交，创建并回读草稿 PR。核对成功进入 `READY` |

- **分支**　目标分支是 PR 要合入的分支。首次开发先拉取远端目标。目标不存在时，优先从 `master` 创建，缺少 `master` 时从 `main` 创建。两者都不存在则停止。创建目标分支需要远端写权限。开发结果发布到独立的 `agent/<run_id>-<会话前八位>` 分支。交付前若目标分支已移动，则停止发布。
- **验收**　验收程序在独立副本中查找 Python 测试。必须有实际运行的新增测试且全部通过。`FAIL` 表示有失败项，默认还可修复一次。`INCONCLUSIVE` 表示证据不足，按限次重验处理。没有有效的通过报告不能交付。
- **核对**　PR 写入后若响应丢失，工单进入 `UNKNOWN`，Worker 自动领取 `RECONCILE` 核对原操作。不会因为网络超时重复创建 PR。审批和前端主动核对接口仍返回 501，自动交付链路不依赖这两个接口。

[状态转换](src/agent_workflow/workflow/domain/state.py) · [步骤分派](src/agent_workflow/workflow/scheduling/runner.py) · [Git 工作区](src/agent_workflow/adapters/workspace.py) · [验收与交付事务](src/agent_workflow/workflow/persistence/completion.py) · [GitHub 网关](src/agent_workflow/adapters/github.py)

## 失败、重试与接管

若验收详情显示 `ModuleNotFoundError`，先对照基线和候选 SHA 检查测试目录及依赖。修好环境并重启使用旧代码的 Worker 后，点击「重新验收」。该操作只排队独立验收，保留失败记录，不重新调用开发 Agent。通过后仍自动创建草稿 PR。详见 [AG-3 重验复盘与流程图](docs/reverification.md)。

[Worker](src/agent_workflow/workflow/scheduling/runner.py) 先通过 `next_step()` 找候选。执行类步骤在领取前检查模型服务，`claim()` 在写事务中重新检查资格，领取后由心跳续租。最终提交会再次核对持有人、代次和租约。`run_once()` 返回 [WorkerOutcome](src/agent_workflow/workflow/execution/contracts.py)，其中 `COMPLETED` 表示这一步已提交，整张工单是否完成要看 `workflow_runs.status`。

| 问题 | 应怎样处理 |
| --- | --- |
| 模型预检失败 | 未领取任务。检查模型名、服务地址与密钥，修好后再运行 Worker。普通检查可缓存 60 秒，手动重试后会强制重新检查 |
| Git 准备失败，还没登记调用 | 核对地址、目标分支和凭据。若详情允许手动重试，原步骤可重新入队，无需伪造一条模型调用 |
| 调用明确失败 | 确认安全、可重试且有剩余次数时，按 `next_retry_at` 延迟重排。配置错误等明确拒绝可修正后从看板重试 |
| Worker 中断或失租 | 新 Worker 先查询最近一次执行。可核实的旧成功只补交结果，可能已执行工具但结果未知时暂停核实 |

`epoch` 记录领取代次，`attempt_no` 在 `ExecutionJournal.begin()` 登记调用时递增，`max_attempts` 默认 3 次，包含首次。`retries_left` 是验收失败后的修复预算，默认 1 次。举例说，首次 Git 拉取失败后手动重试，下一次领取是第 2 代，仍可登记第 1 次模型调用。

手动重试需要后端返回 `allowed_actions` 包含 `RETRY`。接口在同一事务核对身份、请求编号与版本，将工单恢复到 `EXECUTING`，原步骤改为 `PENDING`。卡片回到「待执行」，失败事件保留。详见[执行日志与重试](docs/execution-journal.md#manual-retry)、[租约与接管](docs/workflow-recovery.md)和[异常堆栈](docs/workflow-worker.md#traceback)。

## 查询执行消息

在任务详情展开「执行记录 → 查看本轮消息」。也可先请求 `GET /api/tasks/{run_id}`，取 `steps[].turn_id` 非空的执行步骤，再调用 `GET /api/tasks/{run_id}/turns/{turn_id}/messages`。

| 标识 | 说明 |
| --- | --- |
| `workflow_runs.session_id` | 工作流为每张卡分配的逻辑会话号 |
| `workflow_runs.external_session_id` | 当前绑定的 SDK 会话。开发、写测试、修复切换时可解除绑定 |
| `workflow_agent_turns.sdk_session_id` | 本次实际调用使用的 SDK 会话。查询历史以它为准 |
| `turn_id` 和 `external_turn` | 自研 SDK 和 Codex 按轮次 ID 查询。DeepSeek 使用工作流追踪号定位记录，再按外部会话内的数字轮次读取归档 |

[消息接口](docs/fastapi-workflow.md#turn-messages)只读已确认的执行轮次。工具请求和返回通过 `call_id` 配对，直接显示脱敏后的参数和文本输出。普通对话预览最多 2,000 个字符，工具文本不截断。系统提醒、推理块和 SDK 回放字段不返回。API 需要能读取对应的会话库或 Worker 的 `<data_root>/dsh/`，DeepSeek 归档还需要 `zstd`。没有可展示的原文时返回 `200 []`，轮次不可访问时返回 `404`，归档损坏或存储不可读时返回 `503`。工作流库只保留调用凭据，单靠它无法还原对话。

<a id="database"></a>

## 查询任务模型用量

打开任务详情的「模型用量与费用」，展开「费用明细」。`GET /api/tasks/{run_id}/cost` 与本目录的 `../.venv/bin/python -B -m agent_workflow.metering 4` 共用一个报告器。用量采集按执行尝试统计，计价按已知记录统计。任务失败也保留已知费用。

[配置文件](config/application.toml) 已包含 DeepSeek Flash、V4 Pro 的人民币分时价。按原始事件时间匹配，金额为估算。更新规则后重启常驻 Worker，历史记录可通过[补价命令](docs/metering.md#reprice)单独处理。先检查缺口，再明确选择任务或全库。

```sh
../.venv/bin/python -B -m agent_workflow.metering check-prices
../.venv/bin/python -B -m agent_workflow.metering reprice --all --dry-run
../.venv/bin/python -B -m agent_workflow.metering reprice --run-id 4
```

## 数据库时间格式

[工作流库](sql/schema.sql)包含 9 张业务表。[单任务模型用量与费用](docs/metering.md)由执行日志与模型明细直接关联。Worker 自动记录用量，未配置实际价目时不估算金额。时间字段使用固定东八区（UTC+08:00），格式为 `yyyy-MM-dd HH:mm:ss`。例如 `1798167757726` 存为 `2026-12-25 11:02:37`。普通时间舍去毫秒，未发生的时间保留 `NULL`。看板和 Worker 的接口仍使用 Unix 毫秒，转换集中在 [db_time.py](src/agent_workflow/db_time.py)。

租约到期需要精确到毫秒。例如 `lease_until = '2026-12-25 11:09:10'`、`lease_fraction = '203'` 表示在该秒的第 203 毫秒到期。Worker 比较这两列，避免提前接管。`epoch` 是领取代次，首次领取为 1，接管后递增。

建库脚本可以对当前版本的库重复执行，保留已有业务数据。它不会转换时间字段或重建已有业务表。运行时只使用已建好的数据库。

## 查看字段说明

在 DBeaver 刷新 `workflow.sqlite3` 连接，打开「视图 → column_descriptions → 数据」，或运行下方查询。[建表 SQL](sql/schema.sql) 在字段旁标注中文名称，上方注释解释用途。可重复运行 `../.venv/bin/python infra/init_db.py` 刷新说明视图。

```sql
SELECT column_name, description
FROM column_descriptions
WHERE table_name = 'workflow_steps'
ORDER BY ordinal_position;
```

## 离线测试

```sh
./infra/test.sh
./infra/test.sh --all
../.venv/bin/python -m unittest tests.workflow.test_automated_delivery tests.api.test_turn_messages -v
```

[默认回归](infra/test.sh)包含常规测试、官方 SDK 本地回放及部分执行器练习。`--all` 运行全部常规用例和 `*_lab.py`。测试使用临时数据库、本机回放服务和临时 Git 仓库，GitHub 网络请求由测试替身处理。可在[测试索引](tests/README.md)按功能选择用例。

## 独立安装

在仓库根目录任选一条。uv 会按所选方案同步环境，恢复完整学习环境时重新执行 `uv sync --locked --all-packages --all-extras`。

```sh
uv sync --locked --package agent-workflow --no-dev
uv sync --locked --package agent-workflow --extra deepseek --no-dev
uv sync --locked --package agent-workflow --extra local --no-dev
```

独立安装后可通过 `AGENT_WORKFLOW_CONFIG` 指向部署目录的 `config/application.toml`。配置内相对路径以 `config` 的上级目录为基准。测试套件同时覆盖两种后端，运行全套测试需完整环境。
## English

Run the setup commands above from `agent-workflow/`. The API and Worker share the workflow SQLite file. Initialize it offline and keep the local Harness session database separate. Set `workflow.data_root` once for `workflow.sqlite3`, `workspace/` and `dsh/`. The default is `~/.agent_workflow/data`. Register trusted GitHub URLs before running any tasks. The API only queues work.

Running `worker.py` directly without arguments starts polling. The module and shell entry points process one step by default. Use `./infra/start.sh worker --profile ds_v1 --watch` to poll continuously. Development, test writing and repair use separate SDK sessions. Verification runs Python tests against the exact candidate commit. Once GitHub confirms the draft PR and head SHA, the task reaches `READY`. Merging remains manual.

The board can requeue eligible failed steps and read sanitized turn messages. The API needs access to the original SDK storage and `zstd` for DeepSeek archives. The [delivery guide](docs/automated-development.md) and [API guide](docs/fastapi-workflow.md) cover setup, recovery and troubleshooting in Chinese.
