# Workflow 与 RAG 共用的 Agent Harness

[公共包](../README.md) · [RAG 链路](../../agent-rag/docs/architecture.md) · [Workflow 费用](../../agent-workflow/docs/metering.md)

## 1. 共享 Python 库，各应用独立运行

工作流需要有状态的开发 Agent，RAG 需要可控的文本生成。两者通过同一套调用编号、错误分类与费用协议对接，进程和数据分别归应用管理。无需额外启动网关、迁移任务表或共享登录目录。

```mermaid
flowchart LR
    W["Workflow 启动配置"] --> E["HarnessExecutor"]
    R["RAG 运行配置"] --> G["RagRuntime"]
    E -->|agent| F["HarnessRegistry 按应用装配"]
    G -->|text| F
    F --> A["AgentClient 会话接口"]
    F --> T["TextModel 文本接口"]
    A --> D["DeepSeek Harness"]
    A --> L["local-harness"]
    A --> X["Codex"]
    T --> P["Chat Completions"]
    A --> M["调用日志和 UsageBatch"]
    T --> M
    M --> C["校验、查价、记录"]
    C -->|Workflow 注入| WD[("workflow.sqlite3")]
    C -->|RAG 注入| RD[("data/usage/*.json")]
```

两端各有一个注册表实例。[公共工厂](../src/agent_harness_sdk/factory.py)在选中会话后端时才导入对应依赖。安装文本客户端无需安装开发 Agent。应用间没有导入关系，公共库也不导入业务包。

| 归属 | 保留的职责 | 边界例子 |
| --- | --- | --- |
| Workflow | 任务状态、租约、心跳、调用登记、恢复、工作树、提交检查、PR、任务报表 | 只有持有效票据的 Worker 能提交步骤结果 |
| RAG | 文档、索引、权限、切片、检索、上下文、引用、拒答、评测 | 模型只能建议搜索，Scope 和快照由应用固定 |
| 公共 SDK | 调用参数、会话抽象、计量、价格、诊断、能力路由 | 看得懂 invocation_id，无需认识 run_id 与 chunk_id |
| 供应商适配器 | 启动与恢复会话、协议转换、事件归属、超时、关闭资源 | 把供应商真实结果转为 Completion 或 AgentResult |
| local-harness | 自研模型适配、工具循环、上下文策略、会话持久化 | 滑动窗口和增量摘要继续由本地引擎决定 |

## 2. 两种调用形态

见 [contracts.py](../src/agent_harness_sdk/contracts.py) 和 [registry.py](../src/agent_harness_sdk/registry.py)。`profile` 是受信配置名，模型名称和权限从应用配置装配。Profile 与模型不同，同一个模型可以对应多个不同权限的配置。

- `registry.text(profile).generate(...)` 适合根据给定证据生成答案、改写问题、输出结构化规划动作。无工具、无持久会话，调用方控制上下文。普通问答不需要启动能编辑工程的 Agent。
- `registry.agent(profile).open(...)` 返回可关闭的会话，`session.run(...)` 一轮内部允许多次模型和工具调用。工作流从外部检查任务是否真的产出了目标提交。RAG 要采用此路径，前提是能限制工具、数据和预算。
- `Embedder.encode` 和 `Reranker.rank` 由 RAG 定义。只有真实支持的适配器才注册相应能力。实现远程向量服务时，再为向量或重排的计量单位增加类型与价格规则。

### RAG 的真实装配

[运行时](../../agent-rag/src/agent_rag/runtime.py)读取 `[harness.text]`，按配置名构造 `ChatModel`。以下示例只在本机装配与分配编号，可从仓库根目录执行。

```python
from pathlib import Path
from agent_rag.runtime import build_runtime

runtime = build_runtime(Path("agent-rag"))
model = runtime.registry.text(runtime.settings.profile)
call = runtime.new_call(runtime.trace_id, remaining_ms=5000)
assert call.profile == "rag_readonly"
```

主动执行 `runtime.generate(instruction=..., content=...)` 才会向配置的服务发送问题。`runtime.two_step(retriever)` 则把同一个模型和计量器绑定给检索流程。RAG 仅装配文本能力，文档权限、检索预算和引用核验仍由应用控制。模型接口见 [DeepSeek 对话文档](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 和[缓存用量说明](https://api-docs.deepseek.com/zh-cn/guides/kv_cache)。

## 3. Workflow 怎样执行一次调用

[create_executor](../../agent-workflow/src/agent_workflow/bootstrap.py)按照任务绑定的配置选中客户端，注入同一个 [HarnessExecutor](../../agent-workflow/src/agent_workflow/workflow/execution/executor.py)。[ExecutionJournal](../../agent-workflow/src/agent_workflow/workflow/persistence/turn_store.py)由工作流持有。把 `open` 与 `run` 分开的原因是打开外部会话可能很慢，期间租约可能已经失效。

```mermaid
sequenceDiagram
    participant W as Worker
    participant E as HarnessExecutor
    participant H as 公共 SDK
    participant J as ExecutionJournal
    participant S as 供应商
    W->>E: execute 步骤与工作区
    E->>H: open(scope, external_session_id)
    H->>S: 创建或严格恢复
    S-->>H: 真实会话编号
    H-->>E: AgentSession
    E->>J: begin 登记 STARTED
    J-->>E: invocation_id
    E->>J: check_before_input 复核租约与绑定
    alt 已丧失执行权
        E-->>W: 停止，不发送业务输入
    else 仍持有有效租约
        E->>H: session.run(call, prompt)
        H->>S: 一次业务输入，内部可多次调用模型
        S-->>H: 结果、事件或中断
        H-->>E: AgentResult 或携带部分用量的 CallError
        E->>H: 有回执时计价，交给应用存储
        alt 成功且会话一致
            E->>J: 核验候选提交后确认本轮
            E-->>W: 返回业务结果
        else 明确失败或结果未知
            E-->>W: 抛出带 invocation_id 的中断
            W->>J: 保存失败证据并决定是否重试
        end
    end
    Note over E,H: 离开 with 释放本次运行时，随后 Worker 持有效票据提交步骤结果
```

公共层不通过重新发送业务输入来修复日志、计费或网络错误。会话恢复失败必须返回错误。已发送但没有完成证据时，Workflow 根据执行凭据决定恢复或暂停。

### 四个编号

| 标识 | 生成方 | 复用规则 |
| --- | --- | --- |
| `trace_id` | 业务应用 | 关联一个问题或一条工作链上的多次调用 |
| `external_session_id` | 供应商 | 首次创建后登记，同一供应商、权限和会话范围内才恢复 |
| `invocation_id` | 业务应用 | 真实再次发送分配新号，重放同一结果沿用原号 |
| `source_call_id` | 计量适配器 | 每个模型响应稳定唯一，只有整轮汇总时使用 `@turn` |

Workflow 自己的 `session_id` 仍属于任务。不同开发与测试工作区可以需要独立的外部会话。RAG 的单次文本问答可以完全没有外部会话。更换供应商时禁止把 A 的编号直接交给 B 恢复，也不能把“恢复失败”悄悄改成“新建并重发”。

## 4. 用量、费用和日志

```mermaid
flowchart TD
    A["一次 Invocation"] --> B{"完整 SDK 结果可用？"}
    B -->|是| C["解析本轮结果 events"]
    B -->|否| D["仅回收本轮已观察的事件"]
    C --> E["UsageBatch 对齐 invocation_id"]
    D --> E
    E --> F["校验来源、粒度、互斥 Token 与重复编号"]
    F --> G["CostCalculator 按事件时间查价格版本"]
    G --> H["UsageRecorder 调用应用提供的 UsageWriter"]
    H --> I["按 invocation_id 与 source_call_id 幂等合并"]
    I --> J["Workflow 按任务汇总，RAG 按问题关联回执"]
    E -.-> K["采集失败记录堆栈，保留已有业务结果"]
    H -.-> K
```

- [DeepSeek 解析](../src/agent_harness_sdk/metering/deepseek.py)只读取本次可归属的响应。正常结果与异常回调二选一，不能叠加。失败也可能消耗 Token。`None` 表示未取得证据，`expected_count=None` 表示范围未知，明确零次才可填 0。
- [费用算法](../src/agent_harness_sdk/metering/calculator.py)按事件发生时间、供应商、实际模型与价格版本定价。四类互斥 Token 分别乘每百万单价，合计后转为整数纳单位。缺价保留用量，币种分开显示。开发失败与是否有费用是两条独立事实。
- [写入协议](../src/agent_harness_sdk/metering/recorder.py)只要求 `save`。Workflow 的 `load_task` 和 SQLite 汇总继续留在业务层。RAG 按 `invocation_id` 命名文件，先写临时文件，再以硬链接原子发布。相同回执重放返回 0，内容冲突会报告错误，不能覆盖原记录。
- [日志](../src/agent_harness_sdk/telemetry.py)包含关联号、配置名、阶段、耗时、异常类型。避免记录提示词、原文、密钥和完整通知。计量边界失败保留堆栈并隔离于业务结果，后续只重放计量凭据。主调用失败要向上传播，禁止以空文本伪装成功。
- 两端在自己的 `[metering]` 中选择 `catalog = "deepseek-v1"`，指向同一份[随包发布的价格快照](../src/agent_harness_sdk/metering/deepseek-v1.toml)。可改用独立的 `[[metering.prices]]`，两种模式互斥。版本和生效时间都保留，缺少可核对的模型或价目时显示未计价。
- Codex 的 `usage.total` 是线程累计值。仅新线程首轮可归入当前调用，恢复线程后不拿累计值重复记账。未配置 Codex 单价。自研引擎按整轮记录，不能与逐响应明细同时求和。

**按题示例**　问题 Q15 经过两次规划和一次回答。三个调用共用一个 `trace_id`，各有独立的 `invocation_id`。回答因为长度截断，应用仍保留已取得的用量并报告失败。再次读取这个回执不能产生第四笔费用。

## 5. 新增一个后端的检查表

1. 判断是文本生成还是会话执行。将供应商字段映射放入 [providers](../src/agent_harness_sdk/providers/)，可选 SDK 通过 [factory.py](../src/agent_harness_sdk/factory.py) 延迟导入。
2. 按 [contracts.py](../src/agent_harness_sdk/contracts.py) 提供探活、超时、终态与资源释放。会话型还需验证恢复编号、授权范围和历史归属。
3. 验证成功、拒绝、超时和缺失用量。不能通过重新调用 Agent 来补记账。参考 [Codex 契约测试](../tests/test_codex.py)、[文本测试](../tests/test_text.py) 和 [Workflow 依赖检查](../../agent-workflow/tests/workflow/test_sdk_boundary.py)。
4. 在应用配置中增加新名称，原任务继续使用原配置。回归测试用离线回执或本机服务，禁止把同一真实开发任务同时派给两个供应商。

参考 [DeepSeek Harness Python 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/src/deepseek_harness/client.py) 和 [Codex SDK](https://learn.chatgpt.com/docs/codex-sdk)。具体接口以 [uv.lock](../../uv.lock) 固定版本为准。
