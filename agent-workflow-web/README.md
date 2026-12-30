# AgentFlow · Python Agent 任务看板

[仓库首页](../README.md) · [English](#english) · [前端约定](AGENTS.md) · [技术选型](docs/technology.md) · [架构与 API](docs/architecture.md) · [功能设计](docs/features.md) · [界面截图](docs/ui-design.md) · [Python 工作流手写指南](../agent-workflow/docs/fastapi-workflow.md)

这是 [Agent Workflow](../agent-workflow/README.md) 的 React + TypeScript 看板。任务、步骤、执行消息、可用操作和 PR 链接都来自真实 FastAPI。点击卡片在**居中弹窗**里查看验收条件、任务动态和执行记录。浏览器只保存界面状态，提交与重试由后端入队。

![任务详情居中弹窗](docs/images/detail.png)

## 启动

在仓库根目录打开两个终端。先启动后端。项目默认数据库为 `~/.agent_workflow/data/workflow.sqlite3`，自定义路径请按 [application.toml](../agent-workflow/config/application.toml) 中的 `workflow.data_root` 调整。建表脚本可以离线重复执行。

```sh
uv sync --locked --all-packages --all-extras --python 3.12
.venv/bin/python agent-workflow/infra/init_db.py
./agent-workflow/infra/start.sh
```

在另一个终端从仓库根目录运行[前端启动脚本](infra/start.sh)，建议使用 Node.js 22.12+ 和 npm。

```sh
./agent-workflow-web/infra/start.sh
```

脚本只启动前端。首次运行没有 `node_modules` 时自动执行 `npm ci`，后续直接复用依赖。按 `Ctrl+C` 停止。默认端口被占用时会报错，可显式指定前端端口和后端地址。

```sh
AGENT_API_ORIGIN=http://127.0.0.1:8001 ./agent-workflow-web/infra/start.sh --port 5174
```

打开 [本地看板](http://127.0.0.1:5173/) 或 [FastAPI 文档](http://127.0.0.1:8000/docs)。Vite 开发和预览均将 `/api/tasks` 转发至 `http://127.0.0.1:8000`。其他端口可通过 `AGENT_API_ORIGIN` 指定。部署静态文件时需要配置同源反向代理。本机版本使用固定本地身份，尚无多用户认证，请只绑定回环地址。

## 从卡片跟踪任务

| 看板列 | 何时出现 |
| --- | --- |
| 待执行 | 新任务或等待 Worker 再次领取的执行步骤 |
| 执行中 | Agent 正在开发、补测试、修复，或 Worker 正在创建草稿 PR |
| 失败 | 工单受阻，或执行、验收、交付步骤已失败。查看任务动态中的具体原因 |
| 待验收 | 正在独立验收，或 PR 写入结果待核对。常规交付流程自动推进 |
| 已完成 | 已核对草稿 PR 的任务可查看链接。交付记录只收录 `READY` |

[状态映射](src/domain.ts) 同时读取工单阶段和末步状态。例如 `EXECUTING + PENDING` 显示在「待执行」，`DELIVERING` 显示在「执行中」。

### 操作顺序

1. 按 `N` 新建任务。输入标题和验收条件，确认完整的 GitHub 地址与目标分支。提交后从后端回执读取任务编号。
2. 展开「执行记录」，检查 `session_id` 与 `execute-1`。Worker 尚未领取时，刷新页面仍能看到待执行的原任务。
3. 从卡片菜单选择“以此新建”，原验收条件通过详情接口重新读取。下一次提交会获得新的任务和会话。
4. 在「失败」列打开原任务查看步骤和原因。只有后端确认执行步骤可安全重做且有剩余次数时，才显示「手动重试」。Git 拉取在模型调用前失败时也可重试。解决问题并确认后，原步骤重新排队，保留卡片、会话和历史事件。见[重试与预检流程](../agent-workflow/docs/execution-journal.md#manual-retry)。
5. 在「待验收」列查看验收和 PR 核对进度。验收通过后由 Worker 自动创建草稿 PR，完成卡片可查看链接。详见[自动验收流程](docs/features.md)。

### 查看模型用量与费用

打开卡片，展开「模型用量与费用」下的「费用明细」。总览按币种展示估算费用、已知 Token 和模型调用次数。用量采集按尝试统计，计价按已知用量记录统计。下方按步骤展示开发、写测试、修复及重试的合计。后台[补价](../agent-workflow/docs/metering.md#reprice)后，弹窗会自动更新。

旧任务没有用量时显示「暂无计量」。只有部分数据时显示「已知小计」，未配置匹配价目时保留 Token 并标明「未计价」。所有已登记尝试均可核实时显示「完整估算」。[查看界面截图](docs/ui-design.md)和[计费口径](../agent-workflow/docs/metering.md)。

### 查看本轮消息

在「执行记录」中展开带轮次号的步骤，点击「查看本轮消息」。[TaskApi.turn](src/data.ts) 调用 `GET /api/tasks/{run_id}/turns/{turn_id}/messages`，按顺序展示脱敏的输入、回复与工具调用。每组工具调用按 `call_id` 关联，直接展示参数与文本结果。长输出可以在代码框内滚动查看。服务端遮盖常见凭据，将用户主目录缩写为 `~`。

- 显示「未找到本轮可展示的会话原文」时，后端已确认执行记录，但找不到可展示的消息。原任务动态仍保留。
- 读取失败时，消息区域的「重试」只重新查询。任务详情的「手动重试」会让 Worker 重新领取原步骤。两者的作用不同。
- DeepSeek 消息由 API 进程读取本地归档，需要 `zstd`。自研 SDK 从自己的 SQLite 库读取。详见[消息接口](../agent-workflow/docs/fastapi-workflow.md#turn-messages)。

**执行边界**　提交和重试只入队，执行由独立 Worker 负责。需要连续推进时，在仓库根目录执行 `./agent-workflow/infra/start.sh worker --watch`。该命令会处理匹配配置的真实队列，可能产生模型费用。目标分支缺失时会尝试从远端 `master` 或 `main` 创建。验收通过后可推送任务分支并创建草稿 PR。请先核对 [Worker 配置和权限](../agent-workflow/README.md#verification)。

## 开发测试

在 `agent-workflow-web/` 目录运行。浏览器测试需要仓库根目录的 Python 环境和 Chromium。

```sh
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

[浏览器测试](tests/board.spec.ts) 用独立端口 18170、18171 启动真实 FastAPI 和 Vite，通过 [Python 测试入口](../agent-workflow/tests/serve_task_api.py) 使用临时 SQLite 数据库。`SCREENSHOTS=1 npm run test:e2e` 可刷新截图。测试不复用工作库。

## English

Start the [Workflow API](../agent-workflow/README.md) on port 8000. Run `./agent-workflow-web/infra/start.sh` from the repository root, then open the [board](http://127.0.0.1:5173/). The script runs `npm ci` if `node_modules` is missing. Pass `--port 5174` to change the frontend port. Vite forwards `/api/tasks` to the Python API. Use `AGENT_API_ORIGIN` to change the upstream. Keep this single-user instance on loopback.

A separate Worker processes the queue. Open a card to review the timeline, sanitized turn messages and verification results. Expand the cost breakdown to check recorded tokens, model calls, missing prices and per-step estimates by currency. Retrying a cost or message read only refreshes that section. A confirmed task retry requeues an eligible step. After verification, the Worker publishes the candidate and confirms a GitHub draft PR.
