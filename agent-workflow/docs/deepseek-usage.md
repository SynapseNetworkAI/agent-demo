# 13.2 · 从 DeepSeek Harness 的一次输入提取模型用量

[单任务成本设计](metering.md) · [学习进度](python-agent-plan.md) · [解析实现](../../agent-harness/src/agent_harness_sdk/metering/deepseek.py#L80) · [练习测试](../tests/metering/usage_lab.py#L67)

**执行结果**　每次已登记的 SDK 输入先转换为一个内存中的 `UsageBatch`，再由 [UsageRecorder](../../agent-harness/src/agent_harness_sdk/metering/recorder.py) 计价和保存。每条可核实的模型响应对应一条明细，范围保留在执行尝试上。

## 1. 先在 PyCharm 看见返回值

有两组可对照的数据，来源和用途不同。

| 来源 | 可观察的事实 | 用来练什么 |
| --- | --- | --- |
| 本机安装的 `deepseek-harness-sdk==0.3.0rc2`，官方运行时连接本机回放服务 | 一次独立回放返回 15 个根事件、17 个通知，只有一个最终模型响应。输入 10、输出 1、合计 11 | 确认 `result.events` 结构，检查省略的缓存字段。事件总数可能因环境和会话改变 |
| AG-2 的 `execute-3` 修复步骤，按 SDK 会话号核对的 v4 归档 | 一轮输入，17 个不同的最终模型消息编号，18 次工具调用，18 次工具返回 | 观察多步循环、缓存读取和一个响应触发多个工具的情况 |

**建议的第一个断点**　在 [runtime_lab.py 的回放测试](../tests/workflow/runtime_lab.py#L213) 中停在 `response, = ...` 这一行。选择根目录的 `.venv/bin/python`，工作目录为 `agent-workflow`。右键运行 `RuntimeTests.test_http_submit_run_once_and_resume_after_restart` 的 Debug。这个断点位于恢复会话后的第二次输入，对应 `turn=2`，无需在看板发真实任务。

```sh
../.venv/bin/python -B -m unittest tests.workflow.runtime_lab.RuntimeTests.test_http_submit_run_once_and_resume_after_restart -v
```

在调试器展开 `result.events`，找到类型为 `assistant/message` 的字典，依次看顶层 `time`、`data.message.id` 和 `data.usage`。不要依赖固定数组下标。回放模型返回的用量如下，SDK 负责把本地响应转换成事件。

```json
{"inputTokens": 10, "outputTokens": 1, "totalTokens": 11}
```

另一个观察点是[生产执行器的 session.run](../../agent-harness/src/agent_harness_sdk/providers/deepseek.py)。SDK 的 `deepseek_harness/api.py` 中，`_RunActivity.record` 只把当前根会话的 `session.event` 加入 `RunResult.events`，而 `notifications` 还包含会话树通知。二者有重叠。第一版只看根事件。若存在子 Agent 或内部调用不可见，应标明覆盖范围，避免把根会话数据当作全部费用。

## 2. 一个 Workflow 步骤为什么有 17 条模型消息

```mermaid
sequenceDiagram
    participant W as Workflow 执行器
    participant J as 执行日志
    participant H as DeepSeek Harness
    participant M as 模型
    participant T as 工具
    participant A as 用量适配器
    W->>J: begin 登记 execute-3 的一次尝试
    J-->>W: invocation_id
    W->>H: session.run 调用一次
    loop SDK 内部 17 步
        H->>M: 发送当前上下文
        M-->>H: 最终模型消息及本次 usage
        opt 响应中有工具请求
            H->>T: 执行一个或多个工具
            T-->>H: 返回工具结果
        end
    end
    H-->>W: RunResult，包含本次根会话事件
    Note over W,A: 正常路径取回执，异常路径仅用已收到的通知
    W->>A: DeepSeekTurn 和 invocation_id
    A-->>W: 一个 CALL 批次，17 条可见用量
```

这里有三个不同的层次。Workflow 的 `execute-3` 是修复步骤。SDK 的 `turn=1` 是该修复会话的一次输入。内部 `step=1…17` 是本轮的多次决策。`step` 和 Workflow 的 `step_id` 不能互换。

下面按原始 `seq` 节选归档。`seq` 用于定位事件，不用来标识收费请求。

| seq | SDK step | type | 观察结果 |
| ---: | ---: | --- | --- |
| 4 | — | turn/start | 本轮开始 |
| 16 | 1 | assistant/message | 记录第 1 条用量，10,144 Token |
| 17、20 | 1 | tool/call、tool/result | 工具请求与返回，新增 0 条用量 |
| 24 | 2 | assistant/message | 记录第 2 条用量，11,334 Token |
| 48 | 5 | assistant/message | 记录本步唯一一条用量，16,037 Token |
| 49、52、53、56 | 5 | 两对工具事件 | 同一条响应触发两次工具调用 |
| 152 | 17 | assistant/message | 最终答复也有费用，42,743 Token |
| 154 | — | turn/end | `reason.kind=completed`，不再增加用量 |

工具结果若作为下一次请求的输入，已经体现在下一次模型返回的统计中。不要给工具正文再分词并累加。独立工具服务如有额外收费，需要单独建模。

## 3. 拆开第一条消息

这是 [AG-2 脱敏练习样本](../tests/metering/usage_lab.py#L68)。保留实际事件时间、编号顺序、模型与用量，消息 ID 已替换，省去正文、工具参数、推理信息和回放状态。

```json
{
  "type": "assistant/message",
  "seq": 16,
  "time": 1798275396129,
  "data": {
    "turn": 1,
    "step": 1,
    "message": {
      "id": "m1",
      "role": "assistant",
      "source": {
        "kind": "model",
        "provider": "deepseek-official",
        "model": "deepseek-flash"
      }
    },
    "usage": {
      "inputTokens": 1356,
      "outputTokens": 84,
      "cacheReadTokens": 8704,
      "cacheWriteTokens": 0,
      "totalTokens": 10144
    }
  }
}
```

**最容易取错的字段**　`usage` 和 `message` 都在 `data` 下。消息编号来自 `data.message.id`，用量来自 `data.usage`。第一条响应只请求了工具，即使没有最终回答正文，也要计入用量。

### 从 SDK 到方法参数

[DeepSeekTurn](../../agent-harness/src/agent_harness_sdk/metering/deepseek.py#L18) 是项目定义的输入对象。执行器通过 from_events 将 `result.session_id`、已核实的模型与供应商、当前输入的事件和是否完整组装起来。不要让 `extract` 再从数据库寻找最后一个会话。

- `result.events` 中的每个元素是一个字典。包装成 [TimedEvent](../../agent-harness/src/agent_harness_sdk/metering/deepseek.py#L10) 时，原字典放到 `payload`，顶层 `time` 放到 `at_ms`。因此在方法中先取 `timed.payload`，时间读 `timed.at_ms`。本地最小测试样本允许 payload 省略 time。
- `invocation_id` 单独传入，来源是 [ExecutionJournal.begin](../src/agent_workflow/workflow/persistence/turn_store.py#L96)。新尝试换编号，采纳原执行结果保留编号。不要生成随机的来源编号。
- `complete` 表示调用方能否确认本次输入的计量范围。只有 `turn/end` 不足以证明所有内部调用都可见。练习截取第一条时明确传 `False`。

| ModelUsage 字段 | 来源或判断 | 该样本的预期值 |
| --- | --- | --- |
| source_call_id | SDK 会话号与消息号拼接，中间用冒号 | `sdk-A:m1` |
| provider、model | 检查 `data.message.source` 与已核实的 DeepSeekTurn 是否一致 | `deepseek-official`、`deepseek-flash` |
| created_at | [db_time](../src/agent_workflow/db_time.py) 将原始事件毫秒转为东八区文本 | `2026-12-26 16:56:36` |
| input_tokens | `usage.inputTokens`，本格式已扣除缓存 | 1,356 |
| cache_read_tokens | `usage.cacheReadTokens` | 8,704 |
| cache_write_tokens | `usage.cacheWriteTokens` | 0 |
| output_tokens | `usage.outputTokens` | 84 |
| total_tokens | `usage.totalTokens` | 10,144 |
| duration_ms、charge | 无单次耗时证据，且尚未查价 | 均为 `None` |

**手算**　1,356 + 8,704 + 0 + 84 = 10,144。这里无需从 1,356 再减 8,704。该规则适用于这份 Harness 回执。切换到其他响应协议时要重新核对输入量是否包含缓存。

### created_at 的格式和时间含义

任务日志里 `2026-12-26 16:43:19` 是 AG-2 的 `execute-1` 开始时刻。上例是 `execute-3` 第一条模型响应，它们仅格式相同。不能用步骤开始时间批量填充每次响应。

```text
SDK 的 time / TimedEvent.at_ms       1798275396129
              ↓ db_time，固定 UTC+08:00，舍去毫秒尾数
ModelUsage.created_at / SQLite TEXT   2026-12-26 16:56:36
              ↓ created_at_ms，查价时按整秒转换
PriceCatalog.resolve 的 at_ms         1798275396000
```

`created_at` 记录可观察的响应事件时间，不能推断供应商实际扣款时刻。价目边界按整秒设置，原始的 129 毫秒无法由文本恢复。`duration_ms` 表示持续时长，仍然使用整数。时间缺失不得拿当前时间或字符串占位。

## 4. extract 的处理顺序

```mermaid
flowchart TD
    S["开始，准备按首次出现顺序保存的字典"] --> N{"还有事件吗"}
    N -- 有 --> F{"是 assistant/message 吗"}
    F -- 否 --> N
    F -- 是 --> K{"消息编号有效吗"}
    K -- 否 --> U["标记范围未知，不生成假编号"] --> N
    K -- 是 --> I["首次遇到该编号时登记一个空位"]
    I --> H{"有 usage 吗"}
    H -- 否 --> N
    H -- 是 --> V["核对归属，映射字段，调用 ModelUsage.validate"]
    V -- 无效 --> E["抛出明确的校验异常"]
    V -- 有效 --> D{"该编号已有有效记录吗"}
    D -- 没有 --> W["填入该编号对应的位置"] --> N
    D -- 已有且相同 --> N
    D -- 已有但冲突 --> C["抛出 UsageConflict"]
    N -- 没有 --> Q{"范围已核实、编号齐全且至少登记一个吗"}
    Q -- 是 --> A["expected_count 取不同编号数"]
    Q -- 否 --> B["expected_count 设为 None"]
    A --> R["按首次出现顺序返回非空记录，粒度为 CALL"]
    B --> R
```

### 第一步，准备两个局部变量

用一个 `dict[str, ModelUsage | None]` 保存来源编号与记录。Python 字典保留插入顺序。键存在但值为 `None` 表示看到了响应却没拿到用量。另用一个布尔值记录本次范围是否仍可信，初值来自 `source.complete`。两个变量都属于本次调用，不要放到适配器实例上跨任务复用。

### 第二步，只关注最终模型事件

先判断事件类型。非目标事件直接看下一条，不要预先读取每条事件的 `data.message`。例如 `turn/start` 只有轮次信息。对目标事件逐层确认 `data` 和 `message` 为映射，编号是有内容的字符串。无可靠编号时保留其他有效记录，并让范围变为未知。

若消息给出真实模型和供应商，要与本次输入核对。现阶段约定单模型输入，发现冲突应报告归属错误，避免按错误模型计价。极简样本没有来源信息时才使用外层已核实的值。

### 第三步，先登记编号，再判断 usage

只在新编号首次出现时预留空位。不能每次都重置为 `None`。已有完整记录后来再次收到缺用量的消息时，旧记录仍然有效。区分字典中没有键和已有键但值为空，仅用 `get` 看返回值无法区分这两种情况。

| 顺序 | 收到的消息 | 字典中按出现顺序保存的结果 | 此时已知用量条数 |
| --- | --- | --- | ---: |
| 1 | m1 缺 usage | m1 空 | 0 |
| 2 | m2 完整 | m1 空、m2 有值 | 1 |
| 3 | m1 补齐 | m1 有值、m2 有值 | 2 |
| 4 | m2 重放，缺 usage | 保持上一步 | 2 |

### 第四步，映射并校验

只对当前 SDK 确认可能省略的两个缓存字段，在键缺失时补 0。明确的 `null`、负数、布尔值和小数不能当作 0。普通输入和输出属于必要分项，不要用 `int()` 强转掩盖异常。缺少总数字段时才由四个完整分项相加。上游给出总数就交给 [ModelUsage.validate](../../agent-harness/src/agent_harness_sdk/metering/models.py) 验证，不能先用自行计算的值覆盖矛盾数据。

同一来源编号再次出现，比较归一化后的记录。完全一致就跳过。有差异则抛 [UsageConflict](../../agent-harness/src/agent_harness_sdk/metering/models.py)。不需要比较消息正文或整份原始字典。跨进程重复投递由后续仓储唯一键兜底。

### 第五步，返回批次

`records` 只取字典里已有有效用量的对象，保持首次出现的顺序并转为元组。`expected_count` 表示应有多少条记录。它和 `len(records)` 解决不同问题。

| 本轮证据 | expected_count | records 长度 |
| --- | ---: | ---: |
| 完整，m1 重复两次且用量相同 | 1 | 1 |
| 完整，m1 有用量，m2 缺用量 | 2 | 1 |
| 只看了修复轮第一条消息 | None | 1 |
| m1 有用量，另一个消息缺 ID | None | 1 |
| 中断且没有观察到模型响应 | None | 0 |

只有上层能证明从未发出请求时，才可以登记已确认零消耗。`extract` 不能单凭空列表得出这个结论。批次仅返回原来的 `invocation_id`、`Granularity.CALL`、`expected_count` 和 `records`。

## 5. 如何验证自己写对了

在 `agent-workflow/` 执行以下测试。样本已脱敏，无需启动在线模型。

```sh
../.venv/bin/python -B -m unittest tests.metering.usage_lab.DeepSeekTests.test_archived_model_message -v
../.venv/bin/python -B -m unittest tests.metering.usage_lab.DeepSeekTests -v
```

第一次调试时只观察一条有用量的消息，观察 `source.events[0].payload`。拿到预期日期和 10,144 Token 后，再按顺序测试噪声、遗漏、补齐、重复、冲突和中断。完整修复归档有 17 个不同模型消息，四项汇总为 **26,433 + 432,000 + 0 + 9,046 = 467,479 Token**。这个总数只属于修复步骤。开发和写测试的原始归档在本机没有找到，不能据此报告整张任务的完整费用。
