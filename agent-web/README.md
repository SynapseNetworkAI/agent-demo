# AgentFlow · Python Agent 任务看板

[前端约定](AGENTS.md) · [技术选型](docs/technology.md) · [架构与 API](docs/architecture.md) · [功能设计](docs/features.md) · [界面截图](docs/ui-design.md) · [Python 工作流手写指南](../agent-workflow/docs/fastapi-workflow.md)

在浏览器中提交任务，FastAPI 会把带会话编号的任务、首个执行步骤和事件写入工作流库。点击卡片在**居中弹窗**里查看验收条件、任务动态和执行记录。刷新页面后数据来自 Python。新库没有任务，原浏览器的演示记录不会读取、删除或迁移。

![任务详情居中弹窗](docs/images/detail.png)

## 启动

在仓库根目录打开两个终端。先启动后端。项目默认数据库为 `agent-workflow/data/workflow.sqlite3`，自定义路径请按 [application.toml](../agent-workflow/config/application.toml) 中的 `workflow.database` 调整。建表脚本可以离线重复执行。

```sh
uv sync --locked --all-packages --all-extras
.venv/bin/python agent-workflow/infra/init_db.py
./agent-workflow/infra/start.sh
```

[Worker 的工作目录和自动交付说明](../agent-workflow/docs/automated-development.md)。在另一个终端启动前端，使用 Node.js 22 和 npm。

```sh
cd agent-web
npm ci
npm run dev
```

打开 [本地看板](http://127.0.0.1:5173/) 或 [FastAPI 文档](http://127.0.0.1:8000/docs)。Vite 开发和预览均将 `/api/tasks` 转发至 `http://127.0.0.1:8000`。其他端口可通过 `AGENT_API_ORIGIN` 指定。部署静态文件时需要配置同源反向代理。本机版本使用固定本地身份，尚无多用户认证，请只绑定回环地址。

## 验证

1. 按 `N` 新建任务。输入标题和验收条件，确认完整的 GitHub 地址与目标分支。提交后从后端回执读取任务编号。
2. 展开执行记录，检查 `session_id`、`execute-1`。关闭后刷新页面，任务仍在待执行列。
3. 从卡片菜单选择“以此新建”，原验收条件通过详情接口重新读取。下一次提交会获得新的任务和会话。
4. 在「失败」列打开原任务查看步骤和原因。只有后端确认执行步骤可安全重做且有剩余次数时，才显示「手动重试」。核实配置并确认后，原步骤重新排队，保留卡片、会话和历史事件。见[重试与预检流程](../agent-workflow/docs/execution-journal.md#manual-retry)。
5. 在「待验收」列查看验收和 PR 核对进度。验收通过后由 Worker 自动创建草稿 PR，完成卡片可查看链接。详见[自动验收流程](docs/features.md)。

**执行边界**　提交和重试只入队，执行由独立 Worker 负责。需要连续推进时，在仓库根目录执行 `./agent-workflow/infra/start.sh worker --watch`。这会调用真实模型，并可向登记的仓库推送任务分支和创建草稿 PR。

## 开发测试

```sh
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

[浏览器测试](tests/board.spec.ts) 用独立端口 18170、18171 启动真实 FastAPI 和 Vite，通过 [Python 测试入口](../agent-workflow/tests/serve_task_api.py) 使用临时 SQLite 数据库。`SCREENSHOTS=1 npm run test:e2e` 可刷新截图。测试不复用工作库。
