# 第一天 · 从一条工单跟到第四次模型决策

[四天计划](../python-agent-plan.md) · [离线回放](replay.md) · [下一天，工作流](02-workflow.md)

**进度**　01～04 已实现。用调试器复盘 DISK-17 的两次提问、两次工具调用、四次对话决策和一次摘要请求。第 13 题从 [Workflow 的单任务成本](../metering.md)开始。两种上下文策略的对照保留在[自研引擎选修实验](../../../agent-harness/docs/evaluation.md)。

| 时间 | 要做的事 | 验收 |
| --- | --- | --- |
| 40 分钟 | 画出启动顺序和两层循环 | 说出每个对象创建几次 |
| 80 分钟 | 跟进两次工具调用和最终答案 | 在纸上写出 6 条消息 |
| 70 分钟 | 手算两种策略的输入 | 分清触发阈值、近期原文和摘要预算 |
| 60 分钟 | 跑回放与离线测试，注入一个错误参数 | 能证明哪个动作没有发生 |
| 50 分钟 | 讲解下方追问，选一个回答重录 | 用项目里的函数和测试支持结论 |

## 先定位调用入口

正常命令行走 [run_from_config](../../../agent-harness/src/agent_harness/engine.py)。[回放](replay.md) 刻意从 `run` 进入，自己提供模型与两个工具。这样可以固定每一步决定，不受模型采样影响。

```mermaid
sequenceDiagram
    participant E as engine
    participant S as Session
    participant C as ContextManager
    participant M as Model
    participant T as 本地工具
    E->>S: 追加 t1 用户问题
    loop 同一个 turn_id，直到 Answer 或出错
        E->>C: build(session)
        C->>S: snapshot()
        opt 使用摘要策略且需要压缩
            C->>M: generate_text(旧摘要与新增历史)
            M-->>C: 摘要正文
        end
        C-->>E: 本次可见的 History
        E->>M: decide(history)
        alt 返回 Call 且检查通过
            E->>S: 追加 assistant 请求
            E->>T: 按名称和参数执行
            T-->>E: 字符串结果
            E->>S: 追加同一 call_id 的 tool 结果
        else 返回 Answer
            E->>S: 追加最终回答并结束本轮
        end
    end
    E->>S: 正常退出会话时提交整轮
```

| 断点 | 需要观察的变量 | 为什么放在这里 |
| --- | --- | --- |
| [load_settings](../../../agent-harness/src/agent_harness/config/loader.py) 和 [create_model](../../../agent-harness/src/agent_harness/models/factory.py) | `settings.model.provider`、`settings.context.strategy` | 模型选择和上下文策略是两个独立决定 |
| [ToolRegistry](../../../agent-harness/src/agent_harness/tools/registry.py) | `schemas()` 与 `tools()` | 一个给模型看，一个给引擎执行。两边工具名必须一致 |
| [ContextManager.open](../../../agent-harness/src/agent_harness/context/manager.py) | `model.meter`、`tool_tokens`、`_strategy` | 每次打开管理器时组装一次。普通决策循环复用它 |
| [run](../../../agent-harness/src/agent_harness/engine.py) | `step`、`turn_id`、`request_history`、`decision` | 把完整会话与模型实际收到的输入并排看 |
| [SessionManager.open](../../../agent-harness/src/agent_harness/session/manager.py) 的 `yield` 之后 | `start`、`additions` | 正常退出才从上一次长度取增量，按轮提交 |

## 01 · 预算只扣一次

根据 [Settings](../../../agent-harness/src/agent_harness/config/settings.py) 和 [TokenMeter](../../../agent-harness/src/agent_harness/context/token_meter/base.py) 先做一次口算。下列是教学配置，63 是示例工具估值。

```text
总窗口                                  10,000
对话阈值 min(10,000 × 0.8, 10,000 − 1,024) = 8,000
工具占 63 时，本轮对话消息最多                 7,937
近期完整问答的保留目标 10,000 × 0.2           2,000
独立摘要请求输入上限 10,000 − 192             9,808
```

`build(session)` 在内部比较 `meter.count(可见消息) + tool_tokens` 与 `threshold_tokens`。7,937 是推导值，调用方不用传 `token_budget`。摘要正文的生成上限 `summary_cap` 用于单独的摘要请求。回到正常对话时，按包装后的实际消息重新计量。

**练习**　仅把 `max_tokens` 改成 3,000。新阈值为 7,000，工具占 63 时最多放 6,937 个消息 Token。解释为什么此时不能再扣 3,000。真实用量用模型返回的 `usage` 复核，[分词器练习](../../../agent-harness/docs/token-meter.md)解释了估值差异。

## 02 · 按整轮裁剪

打开 [boundaries 和 split](../../../agent-harness/src/agent_harness/context/window.py)。假设只有一条系统指令、六条已完成消息和一条新问题。`first=1`，`current_start=7`。保持系统指令和当前提问，把 `history[1:7]` 给窗口。若每条计 1、保留目标为 2，则这一轮 6 条全部进入 `older`。只保留最后两条会留下一个缺少请求的工具结果。

将同一个输入分别交给两种策略，预测差异。滑窗只留下系统指令和当前轮。摘要策略在压缩成功时还会带上一条带背景标签的摘要。两者都保留 Session 原文。详见[上下文预算图](../../../agent-harness/docs/context-manager.md#budget-flow)。

## 03 · 手写一轮消息，确认谁有权执行

[回放](replay.md) 中没有系统前缀。以下 t1 是随机 `turn_id` 的简写。

| position | role | call_id | 记录 | 下次决策 |
| --- | --- | --- | --- | --- |
| 0 | user | — | 修复 DISK-17 | 第一次读 1 条 |
| 1 | assistant | read-1 | 请求 `read_rule` | 等工具返回 |
| 2 | tool | read-1 | `free_gib <= 20` | 第二次读 3 条 |
| 3 | assistant | patch-1 | 请求 `propose_patch`，传 `<` | 等工具返回 |
| 4 | tool | patch-1 | v1 已记录，待验收 | 第三次读 5 条 |
| 5 | assistant | — | `Answer` | 当前提问结束 |

工具请求由 [DeepSeekModel.decide](../../../agent-harness/src/agent_harness/models/deepseek.py) 或 Mock 返回 [Call](../../../agent-harness/src/agent_harness/contracts.py)。引擎检查调用 ID、步数、工具是否注册以及 JSON 对象。工具自己核对参数值。即使模型声称“已经批准”，注册表里也没有创建 PR 的函数。

**验收**　把决策上限改成 2。第一步的 `read_rule` 应执行 1 次，第二步的 `propose_patch` 应执行 0 次。用 Mock 分别断言，再检查抛出的异常。

## 04 · 摘要与重启

把断点放在 [SummaryStrategy.build](../../../agent-harness/src/agent_harness/context/summary/strategy.py) 的 `pending`、`older` 和 `store.save`。在回放的第二轮，`current_start=6`，此前没有检查点，`stop=0`。摘要覆盖位置 0～5，`new_stop=6`，第 6 个下标指向新问题。最终回复追加后，数据库保存 8 条消息。

再用[现有 15 条测试](../../../agent-harness/tests/context/summary/test_summary_strategy.py)练一次真正的增量。S1 已覆盖 M1～M8，`pending` 为 M9～M14，当前轮为 M15。在该测试的预算下，新摘要只读 S1、M9、M10。最终发 S2、M11～M15，`stop=10`。重复构建时检查 `generate_text` 的总调用次数仍为 1。对照[摘要流程图](../../../agent-harness/docs/context-compressor.md#summary-flow)。

**已知边界**　当前实现用固定 `retain_tokens` 切分。按每条 1 个单位计算，阈值 8、工具 3、当前问题 1、摘要 1、保留原文 4，合计 9，会拒绝发送并保留旧检查点。把保留原文减为一轮 2 条后总计 7。动态缩小窗口可以留给面试后的优化。

### 现在可运行的检查

以下命令均在 `agent-workflow/` 执行。先读断言，再运行。

```sh
PYTHONPATH=src ../.venv/bin/python -B -m unittest -v \
  tests.models.test_deepseek_loop.DeepSeekLoopTests.test_disk_round_trip \
  tests.models.test_deepseek_loop.DeepSeekLoopTests.test_last_step_does_not_execute_tool \
  tests.engine.test_engine.EngineTests.test_duplicate_id_executes_only_once \
  tests.context.test_context_strategy.ContextStrategyTests.test_large_output_reservation_lowers_threshold_once \
  tests.context.test_boundaries.BoundariesTests.test_15_messages_with_and_without_system \
  tests.context.summary.test_summary_strategy.SummaryStrategyTests.test_incremental_summary_and_reuse \
  tests.context.summary.test_summary_strategy.SummaryStrategyTests.test_summary_timeout_keeps_old_checkpoint
```

这 7 项分别使用已有的磁盘工具样本和模拟消息。DISK-17 的完整回放单独执行。断言至少要能证明最后一步没有多做写入、重复 ID 没有重复执行，以及失败没有覆盖旧摘要。

### 合上电脑前，做三道追问

1. **为什么摘要不走 `run()`？** 在 [ContextCompressor](../../../agent-harness/src/agent_harness/context/summary/compressor.py) 找到纯文本入口。解释如何避免递归压缩、重新执行历史工具和污染会话。
2. **如果工具结果本身超过阈值？** 先保留原件，让上下文只带预览和可回读引用，工具调用与结果仍配对。当前版本会停止，分页属于后续练习。
3. **工具写完后，程序在 `history.append(tool)` 前退出？** 已发生的外部写入无法靠回滚聊天消息撤销。把这段故障带到[第二天](02-workflow.md)，设计一个无需重跑模型即可核对的恢复点。
