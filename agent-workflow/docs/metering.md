# 第 13 题 · 一张任务卡用了多少模型费用

[学习计划](python-agent-plan.md) · [第四天的评测设计](python-agent/04-evaluation.md) · [执行日志](execution-journal.md) · [计量包](../src/agent_workflow/metering/) · [测试](../tests/metering/)

**当前进度**　已有离线建表 SQL、不可变数据对象、协议、方法签名和练习测试。13.1～13.4 的业务方法留给你手写。Worker 仍沿用原有执行流程，尚未采集或展示费用。所有金额均为按 Token 计算的模型费用估算，暂不包括机器、工具、网络和人工成本。

## 1. 先读一张部分可计价的报告

假设 AG-2 有三次 SDK 输入。开发、补测试和修复分别成功，只有修复能找回完整用量。前两步的归档丢失。独立验收还运行了一次测试命令。

| 步骤 | 用途 | 日志中的尝试 | 有效计量行 | 已知 Token | 金额信息 |
| --- | --- | ---: | ---: | ---: | --- |
| execute-1 | DEVELOP 开发 | 1 | 0 | 未知 | 未知 |
| execute-2 | WRITE_TESTS 写测试 | 1 | 0 | 未知 | 未知 |
| execute-3 | REPAIR 修复 | 1 | 17 | 467,479 | 按练习价估算 0.071257 CNY |
| verify | 独立运行测试 | 0 | 无 | 不适用 | 没有调用模型 |
| **任务** | **PARTIAL** | **3** | **17** | **已知 467,479** | **仅 1/3 尝试计量完整** |

看板将来应显示 **已知 0.071257 元，另有 2 次尝试缺少用量**。不能把它当成完整的单任务成本，也不能据此认定一个版本更便宜。示例中的 17 条明细经过人工构造，单价用于验算，不能据此推断实际扣款。打开[对应练习](../tests/metering/report_lab.py)中的 `test_three_steps_only_repair_has_usage`。

## 2. 在哪里采集

`run_id` 是任务，`step_id` 是步骤，`invocation_id` 是一次实际登记的执行尝试。一次 `session.run(prompt)` 可能产生多条最终模型消息，每条又可能请求多个工具。只数工具调用、聊天消息或领取次数都会算错。

- 现有 [ExecutionJournal.begin](../src/agent_workflow/workflow/persistence/turn_store.py) 在发送前返回 `invocation_id`。失败时可能还没有 `turn_id`，所以批次直接引用执行日志。
- [DeepSeek 执行器](../src/agent_workflow/adapters/deepseek.py#L123)和[自研执行器](../src/agent_workflow/workflow/execution/executor.py#L158)都能看到原始回执。后续在该边界收集用量，覆盖异常结束和无最终回答的路径。在转成精简的 AgentResult 后提取会丢失 SDK 字段。
- [独立验收](../src/agent_workflow/workflow/scheduling/runner.py#L415)直接运行 Verifier。写测试的 Agent 与执行测试的验收器是两个步骤。以后如果增加模型评审，再单独登记其调用。
- [Harness 的上下文实验](../../agent-harness/docs/evaluation.md)只针对自研实现。Workflow 统一读取调用凭据，无需假定其他 SDK 也支持同一套滑动窗口和摘要配置。

### 接入后的时序

下图中计量相关箭头是待实现的接入点。现有日志和工作流仍负责业务结果。计量只观察本轮，绝不为补账再次执行任务。

```mermaid
sequenceDiagram
    participant W as Worker
    participant X as AgentExecutor
    participant J as ExecutionJournal
    participant S as Harness SDK
    participant A as UsageAdapter
    participant R as UsageRecorder
    participant D as SQLiteUsageStore
    W->>X: 执行已领取的步骤
    X->>J: begin 登记真实尝试
    J-->>X: invocation_id
    X->>S: 复核执行权后发送一次业务输入
    S-->>X: 响应事件、回执或中断
    X->>A: 提交本次可核实的事件与编号
    A-->>X: UsageBatch 或采集错误
    alt 有可信用量或已确认范围
        X->>R: record
        R->>R: 校验并按发生时刻计价
        R->>D: save 一次短事务
        D-->>R: 新增行数或写入错误
    else 无可靠证据
        X->>X: 标记缺口，保留原始执行结论
    end
    alt 业务回执通过现有校验
        X->>J: confirm_result 调用 complete
        X-->>W: 返回 AgentResult
    else 业务输入失败或结果未知
        X-->>W: 传递原有 AttemptInterrupted
        W->>J: 依据有效租约调用 record_failure_outcome
    end
```

**接入前的故障约定**　计量层抛出原始异常。在执行器边界单独捕获计量故障，记录异常堆栈、任务、步骤和尝试号，不能覆盖 SDK 异常或把已完成的业务输入改成可重试。尽快确认业务结果，计量不持有业务事务。若写入失败，通过已有可靠回执补录，缺少可重放数据就显示未知。后续接线需验证进程在两次提交之间退出时的恢复行为。

## 3. 怎样把不同 SDK 变成统一用量

[ModelUsage 和 UsageBatch](../src/agent_workflow/metering/models.py)不携带原始 JSON。专属解析器按 [UsageAdapter](../src/agent_workflow/metering/recorder.py) 的协议接收各自类型的输入。只保存来源编号、计费路由、模型、计数、时间和价格，不保存 prompt、工具内容、密钥或完整 SDK 事件。

| 来源 | 可核实的范围 | 适配规则 |
| --- | --- | --- |
| [DeepSeekTurn](../src/agent_workflow/adapters/usage/deepseek.py) | CALL，最终模型消息 | 在本次输入内按 `session_id:message.id` 去重。取 `assistant/message` 的 `data.usage`。跳过分片、工具和整轮统计 |
| [LocalTurn](../src/agent_workflow/adapters/usage/local.py) | TURN，每轮最多一个 `@turn` | [RunResult.usage](../../agent-harness/src/agent_harness/harness/result.py) 只有输入合计、输出和总量。保留已知信息，缓存无法拆分时三项输入均空，金额未知 |
| 其他 SDK，后续扩展 | 视有证据的粒度确定 | 先确认返回的是本轮增量还是整个会话的累计值。只有累计快照时先核对同一会话的连续边界，不能将每一轮的累计数相加 |

**DeepSeek 练习采用的事件口径**　`data.message.id` 唯一定位最终消息。`inputTokens` 已表示未缓存输入，`cacheReadTokens`、`cacheWriteTokens` 另计，`outputTokens` 已包含的细分用量不用再加。只有在事件契约明确省略零值时才补 0。不要直接把 Chat Completions 的 `prompt_tokens` 套入这一约定。若两个不同模型共享一次输入，应先分清每条的模型和事件时间，再汇入同一批次。缺少归属证据的行不可猜测。

回执里的根会话事件和实时通知可能重复。第一步只用一种来源。后续扩展到子 Agent 时，需校验父子归属、去重和事件是否齐全。如果只见到根会话或 SDK 隐藏内部重试，不能宣布全部调用已覆盖。发生中断仍可保留已知行，设置 `expected_count=None`。无事件不等于零消耗。

## 4. 数据关系与离线建表

```mermaid
erDiagram
    workflow_runs ||--o{ workflow_steps : contains
    workflow_steps ||--o{ workflow_agent_turns : attempts
    workflow_agent_turns ||--o| workflow_usage_batches : observes
    workflow_usage_batches ||--o{ workflow_model_calls : contains
    workflow_agent_turns {
        string invocation_id UK
        int run_id
        string step_id
        int attempt_no
        string status
    }
    workflow_usage_batches {
        string invocation_id PK,FK
        string granularity
        int expected_count
    }
    workflow_model_calls {
        int id PK
        string invocation_id FK
        string granularity FK
        string source_call_id
        int total_tokens
        string price_version
        int cost_amount
        string currency
    }
```

图中只显示关键列，完整说明见 [schema.sql](../sql/schema.sql#L177) 和 `column_descriptions` 视图。保留原有 8 张业务表，增加两张计量表，不向步骤表重复写总价。

| 数据事实 | 能回答的问题 | 谁负责检查 |
| --- | --- | --- |
| `workflow_usage_batches` 每个尝试至多一条 | 是否采集过、采用何种粒度、应该收到几条 | SQL 主键和范围约束，仓储复核累计条数 |
| `workflow_model_calls` 按 `(invocation_id, source_call_id)` 唯一 | 两次收到同一回执会不会重复收费 | 唯一键兜底，仓储对比原字段。内容冲突需回滚 |
| 复合外键包含粒度 | 同一尝试能否既收 17 条调用又加一条整轮合计 | SQLite 拒绝混存。TURN 固定使用 `@turn` |
| 价格版本、币种、整数金额全有或全空 | 当时是否成功计价 | 缺价仍保留 Token。金额为 0 表示已知免费 |
| 发生时刻 | 应查哪一版价格 | 使用 [db_time](../src/agent_workflow/db_time.py) 转为东八区文本，保留到秒。规则边界按整秒设置，回放按相同精度比较 |

离线练习命令在 `agent-workflow/` 执行。显式传入临时路径不会触碰日常任务库。单元测试会自行建立临时数据库，无需提前运行这条命令。

```sh
practice_dir=$(mktemp -d)
../.venv/bin/python -B infra/init_db.py --database "$practice_dir/workflow.sqlite3"
```

在该库打开以下查询，可核对每列用途。生产接入前再对目标库离线建表。启动 Worker 或创建仓储都不自动建表。

```sql
SELECT table_name, column_name, description
FROM column_descriptions
WHERE table_name IN ('workflow_usage_batches', 'workflow_model_calls')
ORDER BY table_name, ordinal_position;
```

### 重试、接管和并发写入

| 发生了什么 | 预期结果 |
| --- | --- |
| 同一事件再次投递，两条连接同时保存 | 一次新增 1，一次新增 0。同编号不同内容抛 UsageConflict |
| 失租后采用已有执行回执 | 沿用原 invocation_id。epoch 改变不增加一次费用 |
| 任务确实重新发给 Agent | 新尝试有新的 invocation_id。上一次失败的用量也保留 |
| 先到部分事件，后补齐终态 | 范围从未知变为已知。旧通知不能抹去已知范围，也不能超过上限 |
| 后来补到缺失的价格 | 只允许空价格补为一个确定快照。不得用新版本覆盖已计价行 |

持久化时在同一连接开启短写事务、核对归属及已有值，再保存整批。价格计算、模型调用都在锁外完成。明细表没有行时，单靠它无法区分“调用前就中断”和“回执遗失”。额外的批次表保留了这个差别。

## 5. 用纸笔核对金额

[PriceRule](../src/agent_workflow/metering/pricing.py) 匹配供应商、实际模型和调用发生时刻。生效区间含开始、不含结束。重叠规则或非法费率是配置错误。找不到规则就留空。正式计量前应归档不可变价目版本，当前练习只注入内存价目。

| 收费项 | 练习用量 | 虚构单价，CNY / 百万 Token | 对应金额，CNY |
| --- | ---: | ---: | ---: |
| 未缓存输入 | 26,433 | 1.00 | 0.026433 |
| 读缓存 | 432,000 | 0.02 | 0.008640 |
| 写缓存 | 0 | 1.00 | 0 |
| 输出 | 9,046 | 4.00 | 0.036184 |
| **合计** | **467,479** | | **0.071257** |

同价示例可以合并手算。实际逐条按当时的价目计算，四项相加后只舍入一次。用 `Decimal` 和 `ROUND_HALF_UP`，金额存为十亿分之一主币单位。一次缓存命中按示例单价只值 0.00000002 元，存成微元会舍为 0，存成纳元是 20。示例合计 `71_257_000` 纳元。跨币种按币种分别展示，不用浮点数换汇。

## 6. 汇总时如何判断完整性

[TaskCostReporter](../src/agent_workflow/metering/report.py) 从任务全部执行尝试出发，左连接批次和明细。按尝试还原记录后再按步骤分组，避免一对多连接把尝试数放大。任务不存在抛 `KeyError`。已有任务但从未登记过尝试时报告未知。

```mermaid
flowchart TD
    A["按 run_id 读全部尝试与可选计量行"] --> B{"有明细或已确认零消耗吗"}
    B -- 否 --> U["UNKNOWN · 暂无有效证据"]
    B -- 是 --> C["保留所有已知 Token，已定价金额按币种合计"]
    C --> D{"每次尝试均已确定范围、条数一致且每行有价格吗"}
    D -- 否 --> P["PARTIAL · 展示已知小计和完整尝试数"]
    D -- 是 --> F["COMPLETE · 展示完整估算"]
    P --> R["同时返回任务总览和各步骤小计"]
    F --> R
    U --> R
```

- 无批次、空批次且预期未知、预期 1 条但没有明细，都不能证明免费。
- 有证据证明调用前中断，用 `expected_count=0` 和空集合表示。这个尝试可以算完整，不能凭空指定一种货币。
- 统计只覆盖截至读取时已登记的尝试。即使当前完整，运行中的任务仍可能新增修复步骤。用于回归比较时还要固定任务终态与统计截止时间。

## 7. 按方法逐个调试

在 PyCharm 选择根目录 `.venv/bin/python`，工作目录为 `agent-workflow`。先跑默认契约，再单独跑一条练习。第一处断点放在 [ModelUsage.validate](../src/agent_workflow/metering/models.py)。

```sh
../.venv/bin/python -B -m unittest tests.metering.test_contracts tests.metering.test_schema -v
../.venv/bin/python -B -m unittest tests.metering.usage_lab.UsageTests.test_valid_usage -v
```

| 顺序 | 打开的方法 | 测试模块，前缀为 `tests.metering.` | 完成标志 |
| --- | --- | --- | --- |
| 13.1 | [ModelUsage.validate](../src/agent_workflow/metering/models.py) | [usage_lab.UsageTests](../tests/metering/usage_lab.py) | 合法值通过，负数、布尔值、拆分冲突明确报错 |
| 13.2 | [DeepSeek](../src/agent_workflow/adapters/usage/deepseek.py) 和 [Local](../src/agent_workflow/adapters/usage/local.py) 的 `extract` | [usage_lab](../tests/metering/usage_lab.py) | 重放、缺失、整轮汇总三种情况可区分 |
| 13.3 | [resolve](../src/agent_workflow/metering/pricing.py)、[quote](../src/agent_workflow/metering/calculator.py) | [pricing_lab](../tests/metering/pricing_lab.py) | 跨时间边界能查历史价，单个缓存 Token 仍可计价 |
| 13.4 | [record、save、load_task](../src/agent_workflow/metering/recorder.py) | [recorder_lab](../tests/metering/recorder_lab.py) | 允许安全重放，冲突整批回滚 |
| 13.4 | [summarize、for_task](../src/agent_workflow/metering/report.py) | [report_lab](../tests/metering/report_lab.py) | 复现本页开头的三步报告 |
| 13.4 | [离线串联](../tests/metering/pipeline_lab.py) | `pipeline_lab` | 同一输入的两个模型响应重放两次，仍只计两条 |

```sh
../.venv/bin/python -B -m unittest discover -s tests/metering -t . -p '*_lab.py' -v
```

练习开始时应停在 `NotImplementedError`。完成这组测试后再接执行器，增加断点恢复、计量写入失败时业务不重发的集成测试。之后再做只读查询和页面展示，见[后续路线](python-agent/04-evaluation.md)。
