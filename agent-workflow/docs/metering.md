# 第 13 题 · Workflow 单任务用量和费用

[学习进度](python-agent-plan.md) · [DeepSeek 真实事件](deepseek-usage.md) · [执行日志](execution-journal.md) · [任务存储与报告](../src/agent_workflow/metering/) · [公共计量](../../agent-harness/src/agent_harness_sdk/metering/) · [共享设计](../../agent-harness/docs/architecture.md) · [回归测试](../tests/metering/)

**13.1～13.5 已接通。** 打开[任务详情](../../agent-workflow-web/docs/ui-design.md)或运行命令行，可查询开发、写测试、修复及其重试产生的模型用量和估算费用。独立验收调用测试命令，没有模型响应就不创建模型明细。费用只涵盖已观察到的模型 Token。外部工具费、机器和人工成本暂未纳入。

## 1. 怎样读一张任务报告

在 `agent-workflow/` 运行以下命令。替换末尾的任务号即可。该命令只读取 Workflow 数据库，不启动 Worker 或模型。

```sh
../.venv/bin/python -B -m agent_workflow.metering 4
```

[命令入口](../src/agent_workflow/metering/__main__.py)调用 [TaskCostReporter.for_task](../src/agent_workflow/metering/report.py)，返回 `summary` 和 `steps`。先看用量是否收齐，再看已知记录是否定价。要排查历史空金额，见[价目和补价命令](#reprice)。`known_tokens=0` 和 `known_costs=[]` 本身无法证明任务免费。

| 字段 | 含义 |
| --- | --- |
| attempt_count | 实际登记的 SDK 输入尝试数，包括失败、超时、未采集和进行中的尝试 |
| usage_status | 采集状态。`COMPLETE` 全部收齐，`PARTIAL` 只有部分证据，`UNKNOWN` 暂无证据 |
| collected_attempts | 已确认应有条数并收齐记录的尝试数。采集完整度为 `collected_attempts / attempt_count` |
| pricing_status | 已有记录的计价状态。`PRICED` 全部已计价，`PARTIAL` 部分已计价，`UNPRICED` 全部未计价，`UNKNOWN` 没有记录 |
| priced_records | 已保存价格快照的记录数，包括零元。计价完成度为 `priced_records / record_count` |
| missing_breakdown_records | 未计价中缺少输入拆分的条数。其他未计价行可先检查费率与生效时间 |
| complete_attempts | 已确认范围、收齐记录且已计价的尝试数，包括已证实零消耗 |
| record_count | 用量明细行数。整轮汇总一行可能包含多次模型调用 |
| call_records | 能逐次核实的模型调用次数。`record_count - call_records` 是只有整轮汇总的记录数 |
| unpriced_records | 已有用量但尚未计价的行数。缺失的响应没有记录，不计入该值 |
| known_tokens | 已收到的总 Token 数量，尚未计价的记录也计入 |
| known_costs | 按币种分别累计的已定价金额。cost_amount 除以十亿得到主币金额 |
| coverage | COMPLETE 为当前已登记尝试的完整估算，PARTIAL 为部分已知，UNKNOWN 为暂无可核实证据 |

旧任务没有自动回填。举例来说，假设开发和补测试的归档缺失，只有修复步骤能核实 17 个响应并完整计价，报告将显示 3 次尝试、1 次完整、17 行用量、467,479 个已知 Token，整体为 PARTIAL。这里用的是[三步骤报告测试](../tests/metering/report_lab.py)中的情景。仅能在 SDK 归档中看到用量并不会让旧任务的数据库报告自动变成 PARTIAL。

### 13.5 在任务详情里核对费用

打开卡片，找到「模型用量与费用」，展开「费用明细」。每行按步骤编号汇总，同一步的失败和重试都计入。任务金额已经包含下方步骤，不能再加一次。完整度只覆盖目前登记的尝试，运行中仍可能新增费用。

| 看到的状态 | 如何判断 |
| --- | --- |
| 暂无计量 | 还未登记调用，或已有尝试但均缺少可核实的用量。界面明确区分这两种情况 |
| 已知小计 | 已有部分证据。查看完整尝试数、缺口和未计价行数。没有已定价记录时可查看已有 Token |
| 完整估算 | 所有已登记尝试的用量齐全且已计价，或有证据确认零消耗。实际扣款以供应商账单为准 |
| 读取失败 | 在费用区点击「重试」只会重读报告，不影响任务状态、业务重试次数或执行记录 |

例如开发步骤有 12,350 Token，估算 0.01235404 CNY，写测试有 15 Token 但尚未计价。两次尝试都已收齐，**用量采集 2 / 2，计价 1 / 2**。按[浏览器测试](../../agent-workflow-web/tests/board.spec.ts)的练习费率补齐第二步后，采集仍为 2 / 2，计价升至 2 / 2，完整估算变成 0.01237308 CNY。总量仍为 12,365 Token。

```mermaid
flowchart TD
    A["读取一次任务快照，保留失败和中断尝试"] --> B["按 invocation_id 核对 expected_count"]
    A --> C["逐条检查已收到的用量"]
    B --> D["用量采集完整度 · 收齐的尝试 / 全部尝试"]
    C --> E["计价完成度 · 有价格的记录 / 已知记录"]
    D --> F{"所有尝试已收齐且无未计价行？"}
    E --> F
    F -->|是| G["完整估算，按币种显示"]
    F -->|否| H["区分暂无证据、待计价和已知小计"]
```

`expected_count=None` 代表范围未知。假如超时前收到一条有价回执，采集为 0 / 1，计价为 1 / 1，费用仍是已知小计。若只有一次尝试且确认 `expected_count=0`，采集为 1 / 1，计价没有分母，显示破折号，费用为零。为已有客户端保留 `coverage` 和 `complete_attempts` 的综合口径。

```mermaid
sequenceDiagram
    participant UI as 任务详情
    participant API as FastAPI 与 LocalTaskBoard
    participant R as TaskCostReporter
    participant DB as SQLiteUsageStore
    UI->>API: GET /api/tasks/{run_id}/cost
    API->>R: for_task(run_id)，仓储绑定服务端身份
    R->>DB: 同一读事务先校验提交人再读取尝试与用量
    alt 任务不存在或不属于该身份
        DB-->>API: 未找到任务
        API-->>UI: 404
    else 数据库不可用
        DB-->>API: 读取异常
        API-->>UI: 503，允许单独重读
    else 查询成功
        DB-->>R: 保留无明细的尝试
        R-->>API: 任务合计与各步骤小计
        API-->>UI: 200 TaskCostView，金额按币种分别展示
    end
```

[接口](../src/agent_workflow/api/main.py)与命令行使用同一个报告器。HTTP 将 `cost_amount` 的纳单位整数编码成十进制字符串，防止浏览器丢失精度。命令行仍返回整数。前端只做[格式化](../../agent-workflow-web/src/cost.ts)，不会读取 SDK 归档或用当前价目重新计价。弹窗打开期间每 8 秒独立刷新，关闭时取消请求。补价需要后端写入价格快照，仅刷新页面不会给旧任务补价。

## 2. 为什么只用两张表

[UsageBatch](../../agent-harness/src/agent_harness_sdk/metering/models.py) 是一次写入的 Python 参数，也是读取时恢复的内存对象。它没有独立生命周期。一个已登记的尝试至多有一种计量范围，范围直接保存在执行记录，模型明细通过 `invocation_id` 归属该尝试。

```mermaid
erDiagram
    workflow_runs ||--o{ workflow_steps : contains
    workflow_steps ||--o{ workflow_agent_turns : attempts
    workflow_agent_turns ||--o{ workflow_model_calls : invocation_id
    workflow_agent_turns {
        string invocation_id UK
        int run_id
        string step_id
        int attempt_no
        string status
        string usage_granularity
        int expected_usage_count
    }
    workflow_model_calls {
        int id PK
        string invocation_id FK
        string granularity FK
        string source_call_id
        string provider
        string model
        int total_tokens
        string price_version
        int cost_amount
        string currency
        string created_at
    }
```

[离线 SQL](../sql/schema.sql) 共 9 张业务表。`workflow_usage_scope` 是执行日志上的复合唯一索引。明细的 `(invocation_id, granularity)` 必须与父记录的 `(invocation_id, usage_granularity)` 匹配。这个约束可以阻止把一轮合计和 17 条明细叠加。`UNIQUE(invocation_id, source_call_id)` 防止重复记录同一响应。两个执行尝试可以使用相同的上游消息编号。

| 执行日志的 usage_granularity | expected_usage_count | 现有明细数 | 解释 |
| --- | ---: | ---: | --- |
| NULL | NULL | 0 | 未采集，例如启用计量之前的旧任务 |
| CALL | NULL | 2 | 中断或覆盖范围未知，已观察到两个响应 |
| CALL | 0 | 0 | 有证据证明没有消耗。单纯的空响应不能推断为零 |
| CALL | 17 | 15 | 有两条响应缺少用量，等待补齐 |
| CALL | 17 | 17 | 用量齐全，若仍有未定价行则费用为部分已知 |
| TURN | 1 | 1 | 整轮合计，source_call_id 固定为 `@turn` |

以下查询按每次尝试核对明细。`COUNT(c.id)` 避免将左连接中的空行算作一次调用。数据库没有保存具体 Token 时，`SUM` 返回 NULL。

```sql
SELECT t.run_id, t.step_id, t.attempt_no, t.invocation_id, t.status,
       t.usage_granularity, t.expected_usage_count,
       COUNT(c.id) AS actual_count, SUM(c.total_tokens) AS known_tokens,
       COUNT(c.cost_amount) AS priced_count
FROM workflow_agent_turns AS t
LEFT JOIN workflow_model_calls AS c ON c.invocation_id = t.invocation_id
WHERE t.run_id = 2
GROUP BY t.invocation_id
ORDER BY t.started_at, t.step_id, t.attempt_no;
```

## 3. 一次调用如何进入数据库

[装配入口](../src/agent_workflow/bootstrap.py)为统一执行器注入公共价格目录、计算器和工作流用量仓储。配置读取和建表相互独立，运行时不修改表结构。

```mermaid
sequenceDiagram
    participant X as HarnessExecutor
    participant J as ExecutionJournal
    participant M as 公共 AgentSession
    participant A as UsageAdapter
    participant R as UsageRecorder
    participant D as SQLiteUsageStore
    X->>J: begin 登记本次尝试
    J-->>X: invocation_id
    X->>M: 复核租约后发送一次业务输入
    alt 正常返回或返回失败回执
        M->>A: 确认会话归属，解析本次用量
    else DeepSeek 调用中途抛错
        M->>A: 仅取本次已收到的根会话响应，范围未知
    end
    A-->>M: 可归属的 UsageBatch
    M-->>X: 由 AgentResult 或 CallError 带回用量
    X->>R: record 校验并在事务外计价
    R->>D: save 一次事务
    D->>D: 写执行记录的计量字段和模型明细
    alt 计量成功
        D-->>R: 新插入的明细条数
    else 解析、定价或保存失败
        X->>X: 计量边界记录异常堆栈和尝试号
    end
    X->>J: 原业务路径独立确认成功或由 Worker 记录失败
```

- [DeepSeek 适配器](../../agent-harness/src/agent_harness_sdk/providers/deepseek.py)正常返回时使用 `result.events`。抛出传输类异常时使用本次通知回调暂存的根会话响应，两种来源只取一种。未确认来源、返回中断或出现子会话时，不能推断完整计量范围。详见[事件字段与去重](deepseek-usage.md)。
- [自研适配器](../../agent-harness/src/agent_harness_sdk/providers/local.py)读取 [RunResult.usage](../../local-harness/src/agent_harness/harness/result.py)，通过 [LocalUsageAdapter](../../agent-harness/src/agent_harness_sdk/metering/local.py)保存整轮总量与输出。三种输入缺少拆分，金额保留未知。没有回执时不推算用量。
- [Codex 适配器](../../agent-harness/src/agent_harness_sdk/providers/codex.py)只把新线程首轮的累计用量计入当前调用。已有线程的历史总量不重复入账，无法核实增量时保持未知。默认 DeepSeek 价目不会给 Codex 套价。
- [公共计量异常边界](../../agent-harness/src/agent_harness_sdk/telemetry.py)只隔离计量错误。执行确认与费用保存分开提交，进程在两次提交之间中断时可能需要核对原回执。计量缺失不能触发再次调用 Agent。接管已有回执沿用同一尝试，技术重试才使用新的尝试编号。

## 4. 保存和补录

```mermaid
flowchart TD
    A["UsageBatch.validate 校验单批数据"] --> B["按事件时间给未定价行查价"]
    B --> C["BEGIN IMMEDIATE 取得写锁"]
    C --> D{"尝试存在且粒度与条数兼容吗"}
    D -- 否 --> X["回滚并抛出 UsageConflict"]
    D -- 是 --> E["仅更新执行尝试的两个计量字段"]
    E --> F{"按来源编号逐行核对"}
    F -- 新响应 --> I["插入明细"]
    F -- 重放 --> J["保持原记录，允许首次补价"]
    F -- 用量矛盾或改价 --> X
    I --> L{"累计记录超过已知上限吗"}
    J --> L
    L -- 是 --> X
    L -- 否 --> S["提交事务，返回新增行数"]
```

[SQLiteUsageStore](../src/agent_workflow/metering/sqlite_store.py) 取得写锁后重新读取状态。两个并发写者重放同一条响应，返回值分别为 1 和 0。未确认条数可补为已知，旧通知不能反向清空该值。未定价行可以补价，已定价行禁止改价。整批发生冲突时，前面写入的明细和范围变更全部撤销。

恢复时用原 `invocation_id` 和原始用量重新调用 [UsageRecorder.record](../../agent-harness/src/agent_harness_sdk/metering/recorder.py)，不要重发任务。日志状态、租约与重试预算仍由原工作流管理。报告从所有尝试左连接明细，先按尝试归并再按步骤汇总。相同尝试只计一次，步骤内真实重试的费用全部保留。

## 5. 计价和时间口径

[application.toml](../config/application.toml) 通过 `catalog = "deepseek-v1"` 选择[公共版本化价目](../../agent-harness/src/agent_harness_sdk/metering/deepseek-v1.toml)，其中配置了 `deepseek-official` 的两个模型。下表按[官方人民币价目](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)整理，核对日期为 2026-12-27。单位为元 / 百万 Token。

| 模型 | 时段 | 缓存命中输入 | 未命中输入 | 输出 |
| --- | --- | ---: | ---: | ---: |
| `deepseek-flash` | 空闲 / 高峰 | 0.02 / 0.04 | 1 / 2 | 4 / 8 |
| `deepseek-v4-pro` | 空闲 / 高峰 | 0.15 / 0.30 | 4.5 / 9 | 13.5 / 27 |

按北京时间，周一至周五 09:00 至 12:00、14:00 至 18:00 为高峰，包含起点，排除终点。周末和放假日全天按空闲价。项目用 `off_peak_dates` 保存[2027 年放假日期](https://gaj.wuhan.gov.cn/jmzx/gwyxx/202611/t20261106_2875651.html)，周末调休上班也按周末计算。`peak_multiplier` 默认 1，这两个模型配 2。高峰记录的版本号追加 `-peak`。官方价目没有独立缓存写入费率，若 SDK 将写入单列，本项目把这部分互斥用量按未命中价估算。

当前项目估价窗口为 `[2026-12-01, 2028-01-01)`，覆盖现有用量和已配置假期。调价时截断旧版本，追加新版本，更新放假日期并重启常驻 Worker。超出窗口或模型不匹配时保留用量，等待有依据的补价。只有匹配的官方 API 路由使用这些价格。事件时间可能与实际计费时刻有差异，优惠、余额和实际扣费以供应商账单为准。

[ModelUsage](../../agent-harness/src/agent_harness_sdk/metering/models.py) 的 `created_at` 与 SQLite 均使用东八区时间，例如 `2026-12-26 16:43:19`。按原始事件时间转换到整秒，查价时 `created_at_ms` 还原整秒对应的毫秒数。价目使用相同时间精度。`duration_ms` 仍代表耗时。

| 收费项 | 样本 Token | 虚构单价，CNY / 百万 Token | 金额，CNY |
| --- | ---: | ---: | ---: |
| 未缓存输入 | 26,433 | 1.00 | 0.026433 |
| 读取缓存 | 432,000 | 0.02 | 0.008640 |
| 写入缓存 | 0 | 1.00 | 0 |
| 输出 | 9,046 | 4.00 | 0.036184 |
| 合计 | 467,479 | | 0.071257 |

同价例子合并手算。实际由 [CostCalculator](../../agent-harness/src/agent_harness_sdk/metering/calculator.py) 逐条查价。四项相加后用 Decimal 和 ROUND_HALF_UP 舍入一次，单位为十亿分之一主币。例子合计 71,257,000 纳元，单个缓存命中值 20 纳元。总 Token 不重复计价，币种之间不自动换算。新增价目不会自动覆写历史记录。

<a id="reprice"></a>

## 6. 历史补价和重复执行保护

[RepricingService](../src/agent_workflow/metering/repricing.py) 只处理已有用量、价格为空的记录。查询报告和补价都不需要启动 SDK。在 `agent-workflow/` 目录执行以下命令，写入前建议用 SQLite 在线备份保留副本。

```sh
# 扫描全部未计价行，或只检查单个任务
../.venv/bin/python -B -m agent_workflow.metering check-prices
../.venv/bin/python -B -m agent_workflow.metering check-prices --run-id 4
../.venv/bin/python -B -m agent_workflow.metering reprice --all --dry-run

# 写入时按需选择一个范围
../.venv/bin/python -B -m agent_workflow.metering reprice --run-id 4
../.venv/bin/python -B -m agent_workflow.metering reprice --all
```

`unpriced` 为扫描时未计价的记录数，`matched` 为能计价的记录数，`updated` 为本次实际更新数。`matched_costs` 按币种给出匹配记录的估算小计，金额采用整数纳单位。预览时 `updated=0`。`gaps` 按供应商、模型和原因汇总，`NO_PRICE` 表示没有匹配价目，`MISSING_BREAKDOWN` 需要补充输入拆分证据。旧任务没有用量时，补价不能恢复丢失的事件。

```mermaid
flowchart TD
    A["读取指定任务或全库中缺价的记录"] --> B["按原供应商、模型和 SDK 事件时间查价"]
    B --> C{"拆分完整且价目匹配？"}
    C -->|否| D["保留空金额，按原因汇总"]
    C -->|是| E["复用 CostCalculator 逐行估算"]
    E --> F{"选择预览还是写入？"}
    F -->|预览| G["返回匹配条数与小计"]
    F -->|写入| H["BEGIN IMMEDIATE，重读用量核对身份和事实"]
    H -->|其他进程已补价| I["跳过已计价行"]
    H -->|原始用量一致且价格为空| J["更新 price_version、currency、cost_amount"]
    H -->|原记录变化或写入出错| K["整批回滚"]
    I --> L["全部处理成功后提交，返回实际更新数"]
    J --> L
```

一次补价扫描在事务外完成报价，写入时通过 `invocation_id + source_call_id` 重新定位。预览不锁定后续范围，执行时会重新扫描。新调用与补价共用[条件更新](../src/agent_workflow/metering/sqlite_store.py)，不改已有价格或工作流状态。重复执行不会重复累计金额。大库可以分任务执行以缩短写锁时间。

### 真实任务复算

两张任务卡的调用都发生在北京时间 2026-12-27 周日，使用 Flash 空闲价，独立缓存写入为 0。AG-4 虽然验收失败，两次模型执行已经产生 28 条可计价明细。补价不触发 Agent、验收或重试。

| 任务 | 未缓存输入 | 缓存读取 | 输出 | 用量采集 | 计价前 → 后 | 估算费用 CNY |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| AG-3 | 71,381 | 435,328 | 8,187 | 3 / 3 | 0 / 23 → 23 / 23 | 0.11283556 |
| AG-4 | 43,895 | 736,896 | 10,799 | 2 / 2 | 0 / 28 → 28 / 28 | 0.10182892 |

AG-4 的手算结果为 `(43895 × 1 + 736896 × 0.02 + 10799 × 4) / 1000000 = 0.10182892` 元。两张卡共 51 条，合计估算 0.21466448 元。再次运行补价写入 0 条。

## 7. 如何验证

在 `agent-workflow/` 运行默认回归即可覆盖计量和官方 SDK 本机回放。也可单独执行以下命令。[分时和补价测试](../tests/metering/test_repricing.py) 校验项目价目、并发、回滚与命令行预览。写入测试使用临时数据库，不发送付费请求。

```sh
../.venv/bin/python -B -m unittest discover -s tests/metering -t . -p '*.py' -v
../.venv/bin/python -B -m unittest tests.api.test_task_cost -v
../.venv/bin/python -B -m unittest tests.workflow.test_harness tests.workflow.executor_lab.AdapterTests -v
```

[整条计量链路](../tests/metering/pipeline_lab.py) 验证同一输入两个模型响应重放两次仍只有两行。[并发与冲突回滚](../tests/metering/recorder_lab.py) 和 [报告覆盖率](../tests/metering/report_lab.py) 可独立运行。[官方 SDK 回放](../tests/workflow/runtime_lab.py)还会从两张表联合查询，核对一次真实 SDK 输入产生的 11 个测试 Token。
