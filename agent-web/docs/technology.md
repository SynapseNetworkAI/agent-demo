# 技术选型

[项目入口](../README.md) · [架构设计](architecture.md) · [功能设计](features.md) · [界面实拍](ui-design.md)

| 层次 | 选用 | 职责 |
| --- | --- | --- |
| 组件 | React 19、TypeScript | 构建看板、列表与共享的居中弹窗。React 只维护筛选、表单、选中记录等界面状态 |
| 交互 | CSS Grid、原生 dialog、Lucide React | 适配不同屏宽，背景不可交互，Esc 关闭后回到卡片 |
| 领域 | TypeScript class、enum、interface | 对象封装任务编号、状态映射、筛选、复制和可操作性，协议隔离组件与 HTTP |
| 通信 | Vite 7 同源代理、fetch、Zod | Python 接口请求统一发送，响应先做运行时校验，类型从契约推导 |
| 后端 | FastAPI、Pydantic、SQLite | 校验命令、按请求编号去重，持久化后返回真实任务快照 |
| 验证 | Vitest、unittest、Playwright | 分别验证对象边界、事务与跨进程交互。浏览器测试使用真实临时数据库 |

[安装清单](../package.json) 和 [锁定版本](../package-lock.json) 由 npm 管理，Python 依赖沿用 [agent-workflow](../../agent-workflow/pyproject.toml)。浏览器的唯一业务入口是 [TaskApi](../src/data.ts)。网络协议需要 JSON 编码，编码和解析只在 HTTP 客户端完成，组件接收带有类型和行为的对象。

单人学习项目先按页获取全量卡片，在浏览器完成搜索、排序和五列分组。卡片增多后，可以将筛选、统计和分页统一下推到 Python。页面只读轮询，无需浏览器维持工作流生命周期。凭据与仓库访问始终由后端管理。
