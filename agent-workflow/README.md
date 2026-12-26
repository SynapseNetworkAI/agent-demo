# Agent Workflow

[仓库首页](../README.md) · [拆分后的学习计划](docs/next-steps.md) · [SDK 接入与设计](docs/workflow-harness.md) · [单步调试 Worker](docs/workflow-worker.md) · [执行日志与有限重试](docs/execution-journal.md) · [测试索引](tests/README.md)

从看板提交需求、完整 Git 地址和目标分支。FastAPI 将工单写入 SQLite，Worker 按步骤开发、编写测试和独立验收。**验收通过后自动创建草稿 PR，核对成功即完成。** 不需要人工审批，不自动合并。

**目标分支**是 PR 要合入的分支。已有分支直接拉取。缺失时，Worker 在首次开发前从远端 `master` 创建，缺少 `master` 时使用 `main`。两者都不存在则报错。创建目标分支需要写权限，开发代码另行发布到任务分支。详见[分支创建与并发处理](docs/automated-development.md)。

**开始前**　查看[配置、目录结构与流程图](docs/automated-development.md)。按 [application.toml](config/application.toml) 的 `workflow.repositories` 登记有权自动交付的 GitHub 仓库，`workflow.workspace_root` 默认是 `data/workspaces`。每个仓库一份缓存，每次尝试独立检出。

## 本地启动

以下命令在 `agent-workflow/` 运行。首次同步会下载官方 Python 包和对应平台的运行时。可用 `AGENT_WORKFLOW_PYTHON` 指定已有环境中解释器的绝对路径。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
../.venv/bin/python infra/init_db.py
./infra/start.sh
```

[离线建库](infra/init_db.py)、FastAPI 和 Worker 共用本项目 [workflow.database](config/application.toml)，默认路径为 `agent-workflow/data/workflow.sqlite3`。[工作流 SQL](sql/schema.sql) 只定义 8 张 `workflow_*` 表。初始化脚本可重复执行，API 启动时不会创建表。

[启动脚本](infra/start.sh) 默认只运行 [FastAPI](http://127.0.0.1:8000/docs)。另开终端按 [前端说明](../agent-web/README.md) 启动看板。提交任务后，在本目录的第三个终端启动一次 Worker。真实任务会向官方服务发送任务内容并可能产生费用，先在本机设置 `DEEPSEEK_API_KEY`。只想学习时可用下方的离线测试。

```sh
# 只检查工作流库，不初始化 SDK、不请求模型、不领取任务
./infra/start.sh worker --check-db

# 只检查本机运行时和模型列表，不访问工作流库
./infra/start.sh worker --profile ds_v1 --check

# 按默认配置执行队列中的一步
./infra/start.sh worker

# 持续处理全部待办。启动前确认 gh 已登录、Git 可推送，允许 Worker 创建真实草稿 PR
gh auth status --hostname github.com
./infra/start.sh worker --watch
```

正常启动 Worker 会在初始化执行器之前自动做一次[数据库预检](docs/workflow-worker.md#database-check)。预检失败时打印实际库路径及原因，进程以 `1` 退出。检查不会改表或自动升级。`--check-db` 和 `--check` 分别诊断数据库和模型，二者不能同时使用。

**模型配置与重试**　`ds_v1.model` 使用 `GET /models` 返回的精确 ID，例如 `deepseek-flash`。领取前检查失败，修正配置后再次运行 Worker 即可。已被明确拒绝的步骤，按[手动重试流程](docs/execution-journal.md#manual-retry)在原任务弹窗确认。重试保留已有调用记录，不会自动启动 Worker。

**查看本轮消息**　在任务详情中展开「执行记录」。DeepSeek 模式需要 API 能访问 Worker 保存的 `home_root` 归档，并安装 `zstd`。自研模式由 SDK 只读查询会话库。详见[消息查询与脱敏](docs/fastapi-workflow.md#turn-messages)。

排查故障时看 [PyCharm 中的异常堆栈](docs/workflow-worker.md#traceback)。本地日志显示文件、行号和函数名。任务看板和数据库只保留脱敏原因。

[执行器配置](config/application.toml)中的 `ds_v1` 使用 `workspace-write`，工具编辑本次检出的副本，由 Worker 生成提交。`local_v1` 当前缺少文件编辑工具，适合验证 SDK 和对话。自定义配置省略权限时仍使用只读模式。

[健康检查](docs/workflow-harness.md#health)默认开启。有候选时才在领取前检查，失败保留原队列，打印脱敏原因并以退出码 `1` 结束。`health_check_interval = 60` 表示同一个 Runner 对成功和失败结果均复用 60 秒。重启进程会重新检查。列表可访问不保证推理一定成功。

[Worker 调度结果与异常](docs/workflow-worker.md#outcomes)解释了 `run_once()` 的七种返回值。空队列为 `IDLE`，竞争失败为 `CLAIM_CONFLICT`，失去租约为 `LEASE_LOST`。只有提交成功后才会返回 `COMPLETED`、`BLOCKED`、`PAUSED` 或 `RETRY_SCHEDULED`。这些调度结果均正常退出，具体情况看 `本轮调度结果` 日志。已知系统故障单独报错。

## 时间格式与旧库迁移

SQLite 的 15 个时间字段使用固定东八区（UTC+08:00），格式为 `yyyy-MM-dd HH:mm:ss`。例如 `1798167757726` 存为 `2026-12-25 11:02:37`。普通时间舍去毫秒，未发生的时间保留 `NULL`。看板和 Worker 的接口仍使用 Unix 毫秒，转换集中在 [db_time.py](src/agent_workflow/db_time.py)。

租约到期需要精确到毫秒。例如 `lease_until = '2026-12-25 11:09:10'`、`lease_fraction = '203'` 表示在该秒的第 203 毫秒到期。Worker 比较这两列，避免提前接管。`epoch` 是领取代次，首次领取为 1，接管后递增。

旧库升级前先停止使用该库的 API 和 Worker，在 `agent-workflow/` 下按库版本选择命令。运行时不会自动改表。

```sh
# 已是文本时间，旧执行日志每步一条，离线升级为每步多次尝试
../.venv/bin/python infra/init_db.py

# 更早的整数时间库，用这一条同时迁移时间和执行日志
../.venv/bin/python infra/migrate_timestamps.py
```

[离线迁移脚本](infra/migrate_timestamps.py) 默认读取配置中的库，也可用 `--database data/worker-practice.sqlite3` 指定练习库。脚本在数据库同目录的 `backups/` 中保存完整原库，再用一个事务转换数据，核对行内容、外键和完整性。失败会回滚，重复运行会跳过已迁移的库。

## 查看字段说明

在 DBeaver 刷新 `workflow.sqlite3` 连接，打开「视图 → column_descriptions → 数据」，或运行下方查询。[建表 SQL](sql/schema.sql) 在字段旁标注中文名称，上方注释解释用途。完成升级后可重复运行 `../.venv/bin/python infra/init_db.py` 刷新说明视图。

```sql
SELECT column_name, description
FROM column_descriptions
WHERE table_name = 'workflow_steps'
ORDER BY ordinal_position;
```

## 会话绑定与数据库升级

对于时间列已转为文本的旧库，先停止 Worker，在 `agent-workflow/` 执行一次 `../.venv/bin/python infra/init_db.py`，为调用记录补充 `sdk_session_id` 并建立会话唯一索引。已有的 DeepSeek 绑定会保留。尚未绑定的任务仍为空。程序运行时不会建表或自动迁移。

1. `workflow_runs.session_id` 由工作流生成，看板与任务目录使用它。
2. 适配器首次调用 `start_session()`。它把句柄号写入调用日志，任务的 `external_session_id` 仍为 NULL。
3. 得到完整的业务回答后，原子写入 `COMPLETED` 并绑定当前 SDK 会话。切换到写测试或修复步骤时解除绑定，为下一次调用创建独立会话。原 ID 可从 `workflow_agent_turns.sdk_session_id` 追溯。
4. 失租、串号或会话丢失时不换新会话。先核对执行记录。详见[设计、时序图与核对 SQL](docs/workflow-harness.md)。

## 配置与存储边界

- [配置文件](config/application.toml) 中 `harness.default_profile` 决定新任务的执行配置。修改后重启 API 和 Worker。使用 `local_v1` 前请初始化独立的自研会话库。
- 在前端点「新建任务」并提交，FastAPI 负责入队。默认命令每次领取一步，`--watch` 在空闲时等待并继续轮询。`--profile` 选择执行配置，`--database` 仅覆盖本次 Worker 的工作流库。调试看板任务时，API 和 Worker 需要指向同一个库。
- 每张工单在提交时绑定执行配置。重新提交同一请求仍返回原卡片，不能靠改默认值切换旧任务的 SDK。
- 官方 SDK 使用 `data/dsh/<session_id>` 存储运行记录。Worker 从配置的工作根目录分配缓存、临时工作树与验收证据目录。将 GitHub 凭据留在控制进程，避免在地址、表单、提示词或仓库中夹带密钥。
- 开发与补测试以提交 SHA 交接。验收器当前面向可离线运行的 Python unittest，macOS 使用系统沙箱，其他平台需预先构建受信任的 Docker 镜像。没有有效的新增测试时停止交付。
- `workflow_agent_turns` 按尝试保存调用编号和回执，记录失败分类、脱敏文案和采纳代次。只有确定可安全重做且有剩余次数时才会延迟重排。[接管恢复](docs/execution-journal.md#adoption)只补交能够独立核实的候选。完整外部对话由运行时保存。看板的消息、审批和交付核对接口仍是练习。不要用模型的回答冒充 Git 证据。
- 选用 `local_v1` 时，先按 [Harness 说明](../agent-harness/README.md) 初始化会话库。SDK 独立读取 `AGENT_HARNESS_CONFIG` 和 `session.database`，需要 SQLite 和自动保存。工作流根据本库的 SDK 执行凭据核验本轮结果。SDK 保存与步骤提交是两个事务，异常中断后先核对凭据，再决定如何恢复。

## 离线测试

```sh
./infra/test.sh
./infra/test.sh --all
```

[测试脚本](infra/test.sh) 包括[官方 SDK 离线联调](tests/workflow/runtime_lab.py)和[临时 Git 交付测试](tests/workflow/test_automated_delivery.py)。用本地响应回放模型工具请求，验证代码、测试提交、验收、修复与 PR 核对。无需付费密钥。

`--all` 会执行所有常规用例与 `*_lab.py` 测试，包含运行时联调、执行器、续租、心跳和独立验收练习。尚未完成的练习会返回非零退出码。`finish` 已支持登记候选并创建待验收步骤。

**下一步**　[单次续租](tests/workflow/renew_lab.py)已通过测试，[心跳](docs/workflow-recovery.md#heartbeat)已接入 `run_once`，可运行[心跳测试](tests/workflow/heartbeat_lab.py)。运行[接管测试](tests/workflow/test_worker_recovery.py)，再按[学习计划](docs/next-steps.md)接入真实的候选读取器。

## 独立安装

在仓库根目录任选一条。uv 会按所选方案同步环境，恢复完整学习环境时重新执行 `uv sync --locked --all-packages --all-extras`。

```sh
uv sync --locked --package agent-workflow --no-dev
uv sync --locked --package agent-workflow --extra deepseek --no-dev
uv sync --locked --package agent-workflow --extra local --no-dev
```

独立安装后可通过 `AGENT_WORKFLOW_CONFIG` 指向部署目录的 `config/application.toml`。配置内相对路径以 `config` 的上级目录为基准。测试套件同时覆盖两种后端，运行全套测试需完整环境。
