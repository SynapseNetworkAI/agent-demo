# 依赖与扩展

[pyproject.toml](../pyproject.toml) 是安装清单，[uv.lock](../../uv.lock) 记录锁定版本。使用 Python 3.11 及以上，在 `agent-harness` 下运行 `uv sync --locked --all-packages --all-extras`。

| 范围 | 选择 | 用途 |
| --- | --- | --- |
| 已使用 | dataclasses、typing、collections.abc | 冻结消息对象，声明结构化协议和工具映射 |
| 已使用 | unittest | 离线示例和引擎验收 |
| 构建 | setuptools >= 68 | 从 src 发现包，支持安装和打包。直接运行示例无需构建 |
| 已使用 | json、time、sqlite3 | 解析工具参数、控制超时和保存会话，离线维护[建表脚本](../sql/schema.sql) |
| 模型接入 | openai | DeepSeek 模型的兼容接口。API Key 只从环境读取 |
| Token 计量 | tokenizers、transformers、tiktoken | 本地分词器与模型编码，见 [TokenMeter 教程](token-meter.md) |
| 看板 HTTP | FastAPI、Pydantic、Uvicorn | [路由与 OpenAPI](../../agent-workflow/src/agent_workflow/api/main.py)、[参数格式](../../agent-workflow/src/agent_workflow/api/schemas.py)和本机服务 |

## 看板的依赖边界

[领域实体与工作流协议](../../agent-workflow/src/agent_workflow/workflow/domain/entities.py) 只使用标准库和项目内部类型。第一版规划通过 SQLite 步骤表领取工作，用临时数据库与测试替身练习并发、验收和恢复。FastAPI 已接通任务登记、列表、详情和事件读取，后续执行接入顺序见[手写指南](../../agent-workflow/docs/fastapi-workflow.md)。
