# 手写 ContextCompressor · 只总结新移出窗口的完整问答

[窗口与预算](context-manager.md#budget-flow) · [增量摘要流程图](#summary-flow) · [手算一遍](#trace) · [DeepSeek Harness 源码](#harness) · [分步手写](#practice) · [离线测试](#tests) · [接入引擎](#wire)

**当前轮过长时**，从[九条消息的算例](#long-turn)开始，再看 [Harness 压缩与溢出恢复流程图](#harness-long-turn) 和 [agent-harness 的三个演进阶段](#long-turn-plan)。

你用 [SlidingWindow.split()](../src/agent_harness/context/window.py) 已经拿到了 `older, recent`。现在要解决两个问题。

1. 同一次提问里，刚执行完工具又要调用 `build()`。还能用上一次摘要吗？
2. 关闭程序再打开同一个 SQLite 会话，新一轮又挤掉一些历史。怎样让模型只读旧摘要和这次新增的部分？

**保存一份摘要和它覆盖到的位置。每次只对还没被覆盖的历史做窗口选择。** 当前可见消息和工具定义合计低于触发阈值时，直接复用已有摘要。确实需要继续压缩时，让摘要模型把旧摘要和新移出的完整轮次合成一份新摘要。

先记住这三个对象各自回答的问题。

| 对象 | 它要回答的问题 |
| --- | --- |
| `SummaryStore` | 上次总结到了哪里，内容是什么？ |
| `ContextManager` 和 `SlidingWindow` | 这次还放得下吗？如果放不下，新移出的完整问答有哪些？ |
| `ContextCompressor` | 如何把旧摘要和这批问答合成一份更短的文本？ |

[统一摘要器](../src/agent_harness/context/summary/compressor.py) 和 [SummaryStore](../src/agent_harness/session/summary_store.py) 已实现。项目默认运行滑动窗口。[SummaryStrategy.build()](../src/agent_harness/context/summary/strategy.py) 留给你手写，完成后再[切换到摘要模式](#wire)。先看第 1.2 节的设计图。第 1.3 节和 A～E 是独立的固定预算实验。

<a id="trace"></a>

## 1. 用一组消息看懂增量

### 1.1 为什么只保存一段摘要还不够？

假如第一次 `older` 包含 t1、t2，下次对完整历史切分又得到 t1、t2、t3、t4。把第二份 `older` 直接和旧摘要拼起来，t1、t2 就出现了两遍。只比较最后一条消息的文本也不可靠，用户完全可能连续问两次“查磁盘”。

我们用 SQLite 里已有的 `position` 和 Python 切片对齐。下标从 0 开始，`stop` 指向**第一条还没有摘要的原始消息**，右端不包含在摘要内。`turn_id` 用于确定切分边界，UUID 的字典序不代表问答顺序。

```text
原始位置        0      1  2     3  4  5  6     7  8      9
历史          system   t1          t2           t3       t4 正在提问
                       └────── [1, 7) ──────┘
                              摘要 S1                   ↑
                                                       当前轮起点
```

- 位置 0 的系统指令始终单独保留。t2 的四条消息依次是用户、助手工具请求、工具结果、最终回答。
- 第一次压缩后，保存 `stop=7`、`text=S1`。下一次请求组装成 `system + S1 + history[7:]`，原始 `history` 保持不变。
- t4 查询工具并完成后占位置 9～12。t5 从 13 开始。如果 t3、t4 都需要移出，第二次摘要输入就是 `S1 + history[7:13]`，新位置为 `7 + 6 = 13`。
- 每次只有一份生效摘要。新摘要 S2 已经吸收了 S1 的有效事实，请求里只放 S2。摘要不会写进 `session.append()`，因此也不会改变原始下标。

<a id="summary-flow"></a>

### 1.2 增量摘要与 Agent 循环（手写目标）

沿用[预算流程图](context-manager.md#budget-flow)的 DeepSeek 示例。每次任务开始时，`ContextManager.open()` 准备好固定参数。每次决策前只调用 `manager.build(session)`。可选的 `memories` 参数留给后续记忆练习。当前轮包含本次用户提问和本轮已有的全部工具请求、结果。

| 在策略中可读取的值 | 示例 | 什么时候用 |
| --- | ---: | --- |
| `self.threshold_tokens` | 8,000 | 对话输入达到阈值时开始处理，最终输入可等于阈值 |
| `self.tool_tokens` | 63 | 对话请求的工具定义估值，任务开始时计量一次 |
| `self.retain_tokens` | 2,000 | 触发后保留的近期完整问答原文目标 |
| `self.summary_cap` | 192 | 独立摘要请求的固定输出上限，调整触发比例时保持不变 |
| `self.compressor.input_budget` | 9,808 | 摘要请求输入上限，包含指令、旧摘要和新增材料 |

图中蓝色节点分别是摘要请求和对话请求。项目已完成预算初始化，下面的选择、合并和保存流程留给你在 [SummaryStrategy.build()](../src/agent_harness/context/summary/strategy.py) 中手写。

```mermaid
flowchart TD
    P["初始化一次<br/>阈值、保留目标、工具开销<br/>固定摘要上限"] --> A["创建 turn_id<br/>追加提问到 Session"]
    A --> B["build(session)<br/>读取快照，核对检查点"]
    B --> D["system + 已有摘要<br/>+ 未覆盖问答 + 当前轮"]
    D --> E{"可见消息 + 63<br/>≥ 8,000？"}
    E -->|否，直接复用| M["model.decide<br/>请求对话模型"]
    E -->|是| Q{"系统消息 + 当前轮 + 工具定义<br/>已超过 8,000？"}
    Q -->|是| Z
    Q -->|否| F["SlidingWindow.split<br/>按整轮切分未覆盖的问答"]
    F -->|有新增 older| H["ContextCompressor.summarize<br/>合并旧摘要与新增 older"]
    F -->|没有新增 older| X{"总输入仍在<br/>阈值内？"}
    X -->|否| Z["停止请求，保留原检查点"]
    X -->|是| M
    H -->|成功| I["system + 新摘要<br/>+ recent 原文 + 当前轮"]
    I --> J{"摘要有效且<br/>消息 + 63 ≤ 8,000？"}
    J -->|是| K["SummaryStore.save<br/>核对版本并保存新检查点"]
    J -->|否| Z
    K -->|保存成功| M
    K -->|冲突| Y["停止写入，重新读取版本"]
    M -->|Call| T["记录请求，执行工具<br/>用同一 call_id 追加结果"]
    T -->|同一 turn_id| B
    M -->|Answer| R["追加最终回答，结束本轮"]
    classDef model fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef failure fill:#fff1e6,stroke:#c2410c,color:#7c2d12
    class M,H model
    class Z,Y failure
```

- **第一次构建**时没有旧摘要，直接计量完整快照。已有检查点时，核对 `stop` 边界和原文指纹，再跳过它覆盖的原文。位置或指纹失效时先停止复用，避免跳过未总结的消息。
- **达到阈值**时，`recent` 的保留目标为 2,000 Token，只包含近期已完成的整轮问答。第一阶段完整保留系统指令和当前轮。两者连同工具定义已超过阈值时，停止请求，原因见[当前轮过长的算例](#long-turn)。没有新增 `older` 时无需调用摘要模型。
- **两次模型请求分开计量**。[摘要请求](#summary-request)只接收摘要指令、旧摘要和新增 `older`，输入最多 9,808，输出上限 `summary_cap = 192`。回到对话请求，带背景标签的新摘要按实际用量和 `recent`、系统指令、当前轮一起复测，再加上工具估值 63，与 8,000 比较。
- **保存之前**检查摘要是否完整、是否缩短材料。摘要失败或合并后仍超预算时保留原检查点。若缩小 `recent` 重试，新增移出的整轮也要纳入摘要。并发写入冲突时重新读取最新版本，避免重复执行工具。

用同一轮工具调用做一次手算。这里的消息数值为示例估值。

| 时机 | 对话输入 | 行为 |
| --- | --- | --- |
| 用户刚提问 | 7,900 + 63 = 7,963 | 直接调用 `decide()`，得到 `Call` |
| 追加工具请求和结果后 | 8,100 + 63 = 8,163 | 达到阈值，选择需要压缩的旧问答 |
| 新摘要和保留原文组装后 | 2,450 + 63 = 2,513 | 校验通过并保存检查点，再次调用 `decide()` |

如果第二次返回 `Answer`，本轮共有 **2 次对话决策、1 次摘要请求**。下一轮先复用这份摘要，计量时跳过它覆盖的原文。

### 1.3 固定预算实验，跟踪五次 build()

为了能手算，第 6 节让每条消息固定占 10 个练习单位。实验中恰好等于 90 时可以直接返回，超过 90 后才把目标降到 72，给摘要消息预留 20。这里的 72 仅用于复现实验。第 1.2 节的配置方案已经用过一次 `threshold_ratio`，无需再乘 80%。

| 请求前的状态 | 计量对象 | 操作 | 返回给对话模型 | 摘要调用累计 |
| --- | --- | --- | --- | --- |
| t4 刚提问 | 全量 100 | 可保留旧原文约 72 − 20 − 20 = 32。保留 t3，压缩 t1、t2 | system、S1、t3、t4，共 50 | 1 |
| 重复构建或重启后重试 | 当前可见 50 | 复用 S1 | 同上 | 1 |
| t4 追加工具请求与结果 | 当前可见 70 | 复用 S1 | system、S1、t3、t4 的三条消息 | 1 |
| t4 已完成，t5 刚提问 | 当前可见 90 | 刚好装下 | system、S1、t3、t4、t5 | 1 |
| t5 追加工具请求与结果 | 当前可见 110 | 可保留旧原文约 72 − 40 − 20 = 12。合并 S1、t3、t4 | system、S2、t5 的三条消息，共 50 | 2 |

这五次调用里，`build()` 负责选择上下文，`summarize()` 只运行两次。正常回答和摘要是两种模型请求，应该分别记录次数和用量。

<a id="harness"></a>

## 2. DeepSeek Harness 到底怎么做？

本节按官方仓库 [deepseek-ai/deepseek-harness 的提交 9e7a095](https://github.com/deepseek-ai/deepseek-harness/commit/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b) 核对。先读 [compaction-basic 中文说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#L110-L137)。这里讨论该插件的自动压缩路径，参数和启用的插件会影响实际行为。

复习时注意版本差异。这里讲按 Token 留出近期原文的策略。[第 9 节](#harness-long-turn) 对照另一个提交 `e018ed8`，解释它如何识别未读工具步骤，以及为何一次提问还没结束就可以压缩。

### 2.1 先理解 surface

把会话日志理解为“发生过哪些事”，把 `session.surface.nodes` 理解为“按日志回放后，当前哪些节点对模型可见”。压缩操作也会留下事件。回放时，一条摘要替代选中的旧范围。后续计量和选区都在更新后的可见节点上进行。

```text
可见历史 0     system | t1 t2 | t3 t4
第一次替换     system |   S1  | t3 t4
追加问答后     system |   S1    t3 t4 | t5
第二次替换     system |       S2      | t5
```

这里的 t1～t5 用整轮画图方便对照。Harness 实际选择连续的可见节点，检查工具调用和结果的边界。上次摘要如果落在新选区内，它就是新一轮摘要输入的一部分。这一点也写进了 [摘要提示词的合并规则](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts#L35-L53)。本教程用一行 SQLite 记录和一个位置模拟“只替换历史前缀”的常见情况，Harness 还支持对指定中间范围做替换。

### 2.2 顺着源码逐步跟踪

| 步骤 | 可以打断点的位置 | 观察什么 |
| --- | --- | --- |
| 1. 判断是否需要处理 | [index.ts · agent/pre-step](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L191-L228) · [compactPressure](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L346-L400) | 先测量。低于阈值直接返回。达到阈值后，可选的工具结果修剪器先运行，再计量，有机会省掉摘要请求。 |
| 2. 选择范围 | [region.ts · selectCompactableRange](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L118-L155) · [边界校验](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L338-L363) | 保护开头系统节点。从尾部累计近期内容，到达保留目标后再移动切点，避免拆散工具调用及结果。保留量可以因配对而增加。 |
| 3. 准备摘要输入 | [region.ts · buildSummarizationInput](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L539-L570) | 从当前选区派生消息，带上系统头和最近请求的工具定义，尽可能让服务端复用请求前缀。旧原文被替换后不会自动重新展开。 |
| 4. 独立调用摘要模型 | [summarizer.ts · summarizeWithLlm](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts#L103-L158) · [输出处理](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts#L161-L197) | 末尾加入压缩指令，用 `purpose: 'compaction'` 标识辅助请求。只取可用的文本，拒绝截断和空摘要。推理和工具调用不会作为摘要正文。 |
| 5. 验证与写入 | [region.ts · 缩减检查](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L393-L448) · [写入替换事件](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L476-L528) | 比较包装后的摘要与被替代内容的 Token，重新检查选区稳定性。摘要事件记录来源，带 `surfaceOp: replace` 的 user 消息改变可见范围。 |
| 6. 再测量与恢复 | [事务起止](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L174-L254) · [请求溢出处理](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L240-L283) | 已完成替换会在后续请求中复用。常规压缩后仍有压力可有限重试。服务端确认溢出时另走恢复分支，替换代数前进才有重试依据。 |

```mermaid
sequenceDiagram
    participant A as Agent
    participant P as compaction-basic
    participant S as 会话日志与可见历史
    participant L as 摘要模型
    A->>P: agent/pre-step
    P->>S: 按当前可见节点测量
    alt 低于阈值或修剪后已足够
        P-->>A: 继续本次决策
    else 仍需摘要且有安全选区
        P->>S: compaction/start
        P->>L: 系统头、选区消息、工具定义和压缩指令
        L-->>P: 辅助请求的输出
        alt 有效、足够短且历史稳定
            P->>S: compaction/summary
            P->>S: user/message 携带 replace 操作
        else 摘要失败或选区变化
            P-->>P: 放弃本次摘要替换
        end
        P->>S: 尝试记录 compaction/end
        P-->>A: 按触发路径复测或处理错误
    end
```

### 2.3 三个容易混淆的预算

按 [config.ts 的计算逻辑](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/config.ts#L145-L210)，令 W 为上下文窗口、O 为预留输出、B 为额外余量。该版本 [默认配置](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#L64-L80) 下，压力阈值是 `floor(min(W × 0.8, W − O − B))`，B 默认 65,536。近期原文保留目标是 `floor((W − O) × 0.16)`，摘要模型另有输出上限。保留目标与压缩触发条件是两个独立的判断。

[项目配置](../config/application.toml) 用总窗口计算触发阈值和保留目标，未额外设置固定安全余量。下文独立实验中的 80% 是旧版实验参数，仅供对照，切勿在实际配置的阈值上再次乘 80%。实际配置和计算示例见[上下文预算](context-manager.md#wire)。

<a id="practice"></a>

## 3. 第一步，记录摘要覆盖到哪里

独立实验和项目使用不同的预算接口。当前项目已提供存储、计量器、窗口和摘要器。下面的文件表便于定位各模块。

| 步骤 | 练习内容 | 项目文件 |
| --- | --- | --- |
| A | 认识 `History` 和 `Message` | [contracts.py](../src/agent_harness/contracts.py) |
| A、B | `Checkpoint`、`SummaryConflict`、`fingerprint` 与 `SummaryStore` | [session/summary_store.py](../src/agent_harness/session/summary_store.py) |
| A、C | `boundaries` 与 `SlidingWindow.split` | [context/window.py](../src/agent_harness/context/window.py) |
| A、C | `background` 与 `SummaryStrategy` | [context/summary/strategy.py](../src/agent_harness/context/summary/strategy.py) |
| D | 用同一份摘要逻辑调用模型的 `generate_text()` | [ContextCompressor](../src/agent_harness/context/summary/compressor.py) · [Model 协议](../src/agent_harness/contracts.py) |
| E | `DemoMeter`、`RecordingCompressor`、`tool_pair`、`check_lab` 和 `check_adapter` | [tests/context/summary/context_compressor_lab.py](../tests/context/summary/context_compressor_lab.py) |

文中 A～E 也可以依次写进独立的 `agent-harness/compressor_lab.py` 做单文件实验。第 6 节的命令按单文件实验编写。第 7 节使用项目中的包。使用项目骨架时，从上表对应模块导入各个类，补齐 E 部分的运行入口后执行 `../.venv/bin/python -m tests.context.summary.context_compressor_lab`。两种练习方式任选其一。

调用 `summarize(older, max_tokens=...)` 时，策略把上一份摘要作为第一条背景消息，随后只放刚移出的原文。摘要器无需查询数据库或判断当前是第几轮。

### A · 定义位置、摘要和消息边界

```python
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from agent_harness.context.summary.compressor import ContextCompressor
from agent_harness.context.window import SlidingWindow
from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import Message, Model
from agent_harness.session import Session, SessionManager
from agent_harness.session.sqllite.store import SQLiteSessionStore
from agent_harness.session.store import validate_turn

History = tuple[Message, ...]


class SummaryConflict(RuntimeError):
    """摘要对应的原文或版本有变化，需要重新读取会话。"""


@dataclass(frozen=True)
class Checkpoint:
    # stop 是原始会话中的绝对位置，下一次从 history[stop:] 开始。
    stop: int
    text: str
    # 用原文指纹识别同一 ID 下的截断、重建或修改。
    digest: str
    # 每次成功替换时加一，用来发现并发覆盖。
    version: int


def fingerprint(messages: History) -> str:
    # 对完整字段做稳定序列化，避免仅比较长度或最后一条用户问题。
    payload = json.dumps([asdict(m) for m in messages], ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def background(text: str) -> Message:
    # 摘要是可能有误的历史资料，不把模型生成的内容提升为系统指令。
    # 只在组装请求时包装，数据库中的 text 始终存纯摘要。
    return Message("user", "【历史摘要，仅作背景，以当前指令为准】\n" + text)


def boundaries(history: History) -> tuple[int, int]:
    """返回系统前缀结束位置和当前轮的起点。调用点在 model.decide 之前。"""
    first = 0
    while first < len(history) and history[first].role == "system":
        first += 1
    if first == len(history):
        raise ValueError("缺少本轮用户提问")

    # 按连续相同的 turn_id 分组，并保留切片所需的原始下标。
    groups = []
    seen = set()
    offset = first
    for tid, items in groupby(history[first:], key=lambda m: m.turn_id):
        group = tuple(items)
        if not tid or tid in seen or any(m.role == "system" for m in group):
            raise ValueError("轮次缺少 ID、不连续，或系统消息不在开头")
        seen.add(tid)
        groups.append((offset, tid, group))
        offset += len(group)

    # 复用当前仓库串行引擎的校验规则。历史轮必须以最终回答收尾。
    for _, tid, group in groups[:-1]:
        validate_turn(tid, group)

    # 当前轮可能只有 user，也可能已追加若干组 assistant 调用和 tool 结果。
    # 用一个临时结束标记复用完整轮校验。它只存在于校验用的元组里。
    current_start, tid, current = groups[-1]
    validate_turn(tid, current + (Message("assistant", "", turn_id=tid),))
    return first, current_start
```

**自检。** 对于第 1 节中 t4 刚开始时的历史，`boundaries(history)` 应返回 `(1, 9)`。如果 t4 刚写入工具请求还没收到结果，校验会失败。引擎本来就应该在追加完整工具对之后才再次请求模型。这里约定 `build()` 总是在用户问题已追加、最终回答尚未生成时调用。单独查看已完成的历史请用 `session.snapshot()`。

### B · 用 SQLite 保存一份可恢复的摘要

会话、消息、摘要和索引都由 [sql/schema.sql](../sql/schema.sql) 离线创建。正式使用前按 [SessionManager 教程](python-session-manager.md#turn-id) 初始化数据库。`SummaryStore` 接收已准备好的连接，构造方法只保存参数。

按 `(session_id, policy)` 隔离记录。`policy` 是你定义的策略版本，例如 `deepseek-flash:summary-v1`。更换不兼容的提示词、数据范围、摘要格式或模型时使用新版本。若有多个用户或工作区，还需把其身份纳入隔离范围。

```python
class SummaryStore:
    def __init__(self, db: sqlite3.Connection, policy: str, *,
                 check_saved: bool = True):
        # 使用专用连接，调用方负责关闭。持久模式连接到会话所在的 SQLite 文件。
        self.db = db
        self.policy = policy
        self.check_saved = check_saved

    def load(self, sid: str) -> Checkpoint | None:
        row = self.db.execute("""
            SELECT stop, summary, digest, version FROM context_summaries
            WHERE session_id = ? AND policy = ?
        """, (sid, self.policy)).fetchone()
        return Checkpoint(*row) if row else None

    def save(self, sid: str, old: Checkpoint | None,
             prefix: History, text: str) -> Checkpoint:
        # prefix = history[:new_stop]，包含系统头用于识别来源。
        # 系统头始终单独发给模型，不作为已经摘要的正文。
        start = old.stop if old else 0
        if len(prefix) <= start or not text.strip():
            raise ValueError("摘要为空或覆盖位置没有前进")
        new = Checkpoint(len(prefix), text, fingerprint(prefix),
                         old.version + 1 if old else 1)

        # 摘要模型已经在外面调用完毕。这里只处理版本比对和数据库写入。
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.load(sid) != old:
                raise SummaryConflict("另一请求已更新摘要，请重新读取")

            if self.check_saved:
                # 核对本次新增覆盖范围。旧范围依赖追加写入约定及 build 的指纹检查。
                # 不允许将尚未提交的用户问题或工具结果写入持久摘要。
                rows = self.db.execute("""
                    SELECT position, role, text, call_id, tool_name, raw_message, turn_id
                    FROM messages WHERE session_id = ? AND position >= ? AND position < ?
                    ORDER BY position
                """, (sid, start, new.stop)).fetchall()
                if len(rows) != new.stop - start:
                    raise SummaryConflict("本次摘要包含尚未保存的原文")
                for expected, row in enumerate(rows, start=start):
                    if row[0] != expected or Message(*row[1:]) != prefix[expected]:
                        raise SummaryConflict("SQLite 原文与会话快照不一致")

            # 检查、更新摘要文本、移动 stop 都在同一写事务中完成。
            self.db.execute("""
                INSERT INTO context_summaries
                    (session_id, policy, stop, summary, digest, version)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, policy) DO UPDATE SET
                    stop = excluded.stop, summary = excluded.summary,
                    digest = excluded.digest, version = excluded.version
            """, (sid, self.policy, new.stop, new.text, new.digest, new.version))
        return new
```

**为什么能在本轮 `run()` 返回之前保存摘要？** 这个项目的 [SessionManager.open()](../src/agent_harness/session/manager.py) 在正常退出时才保存本轮。上面的持久摘要只允许覆盖以前已经成功保存的完整轮次。就算当前请求最后失败，摘要指向的旧原文仍然有效。若一个 `with` 内连续执行多次 `run()`，前一次还没有落库，持久检查可能拒绝新摘要。练习中沿用现有入口，一次 `open()` 执行一次 `run()`。

这张表保存可以从原文重建的派生数据。删除会话时应同时清理各个策略版本的摘要。摘要与原文具有相同的隐私要求。指纹只能发现内容变化，无法验证摘要语义，也不会加密明文。

## 4. 第二步，在 build() 中只选择新增材料

### C · 处理缓存命中、增量合并和失败

项目练习请对照[第 1.2 节流程图](#summary-flow)自行完成。下面折叠的是固定预算实验，配合第 6 节的测试使用。

<details>
<summary>展开独立实验 C（固定预算 90）</summary>

先写下面三行关系，再看实现。`stop` 和 `current_start` 都属于原始快照，`delta` 是对局部切片执行 `split()` 后返回的 `older`。

```text
pending  = history[stop:current_start]
delta, recent = window.split(pending, retain_tokens=可用于旧原文的预算)
new_stop = stop + len(delta)
```

```python
class SummaryExercise:
    def __init__(self, meter: TokenMeter, compressor: ContextCompressor,
                 store: SummaryStore, *, message_limit: int, summary_cap: int):
        self.meter = meter
        self.window = SlidingWindow(meter)  # 组合复用窗口切分
        if summary_cap <= 0:
            raise ValueError("摘要预算必须大于零")
        self.compressor = compressor
        self.store = store
        self.summary_cap = summary_cap
        if message_limit <= 0:
            raise ValueError("消息预算必须大于零")
        self.message_limit = message_limit

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History:
        if memories:
            raise NotImplementedError("本练习暂未给长期记忆分配预算")

        # 1. 快照只读一次，所有位置都以它为准。
        h = session.snapshot()
        first, current_start = boundaries(h)
        system = h[:first]
        current = h[current_start:]
        sid = session.session_id
        old = self.store.load(sid)

        # 2. 没有摘要时从系统头之后开始。已有摘要必须停在完整问答边界。
        stop = old.stop if old else first
        if old:
            if not (first < stop <= current_start) or h[stop].role != "user":
                raise SummaryConflict("摘要位置失效，请检查会话和策略版本")
            if old.digest != fingerprint(h[:stop]):
                raise SummaryConflict("已摘要原文发生变化，请从原文重建")
        previous = (background(old.text),) if old else ()
        pending = h[stop:current_start]

        # 3. 最重要的快速路径。即使 SQLite 中有很多旧记录，
        #    这里只计算实际可见的消息。刚好等于预算时直接返回。
        visible = system + previous + pending + current
        if self.meter.count(visible) <= self.message_limit:
            return visible

        # 4. 当前轮包括用户问题和本轮所有工具对，永远不交给摘要模型。
        required = self.meter.count(system + current)
        if required > self.message_limit:
            raise ValueError("系统消息和当前轮已超预算，请处理长输入或工具结果")
        if not pending:
            raise ValueError("没有更多已完成轮次可以压缩，请调整预算")

        # 5. 按软目标为近期原文分配空间。各段计量只能用于规划。
        #    分开计算再相加可能和整组分词不同，第 7 步会重新核对。
        target = self.message_limit * 4 // 5
        keep = max(0, target - required - self.summary_cap)
        delta, recent = self.window.split(pending, retain_tokens=keep)
        if not delta:
            raise ValueError("没有新移出的完整问答，请降低保留量")
        new_stop = stop + len(delta)

        # 6. 这一行是唯一触发摘要模型的位置。旧摘要最多出现一次。
        material = previous + delta
        reply = self.compressor.summarize(material, max_tokens=self.summary_cap)
        text = reply.text.strip()
        if not text or reply.call_id is not None:
            raise ValueError("摘要必须是非空纯文本")
        summary = (background(text),)
        size = self.meter.count(summary)
        if size > self.summary_cap or size >= self.meter.count(material):
            raise ValueError("摘要含包装后超限，或没有缩短输入")

        # 7. 把最新摘要、近期原文和当前轮一起计量。通过所有检查才保存。
        result = system + summary + recent + current
        if self.meter.count(result) > self.message_limit:
            raise ValueError("合并后仍超预算，请调小摘要或近期原文预算")
        self.store.save(sid, old, h[:new_stop], text)
        return result
```

**自检。** 在 `material = previous + delta` 处设置断点。第二次真正压缩时，第一条应是 S1，之后只有 t3、t4。检查 `new_stop == current_start - len(recent)`，再看 `session.message_count`，整个选择过程不会追加任何摘要消息。

为什么还要检查 `size >= meter.count(material)`？如果两个简短问题原本只占 50 Token，模型写了 150 Token 的总结，即使没超摘要上限，这次“压缩”也会让输入变长。这里采用失败就停止的教学策略。真实服务可以在不移动 `stop` 的前提下改用更短的指令有限重试，或显式退回普通窗口并提示丢失了部分背景。


</details>

<a id="summary-request"></a>

## 5. 第三步，单独发起一次摘要请求

### D · 复用同一个 ContextCompressor

[ContextCompressor](../src/agent_harness/context/summary/compressor.py) 接收由工厂创建的 `model` 实例。对话和摘要共用这一个实例和计量器。对话走 `decide()`，摘要走 [Model.generate_text()](../src/agent_harness/contracts.py)。下图展开[第 1.2 节](#summary-flow)中的一次 `summarize()`，使用相同的 DeepSeek 示例预算。

```mermaid
sequenceDiagram
    participant S as SummaryStrategy
    participant C as ContextCompressor
    participant T as model.meter
    participant M as Model 适配器
    S->>C: summarize(旧摘要 + 新增 older)
    C->>C: 构造 system 指令和 user 数据
    C->>T: count(完整摘要请求)
    alt 输入超过 9,808 Token
        C-->>S: 报错，不调用模型，不更新检查点
    else 预算充足
        C->>M: generate_text，禁用工具，输出上限 192
        alt 生成失败、截断或正文为空
            M-->>C: 生成失败或无有效正文
            C-->>S: 报错，保留原检查点
        else 生成成功
            M-->>C: 完整正文
            C-->>S: 临时 Message
            S->>S: 包装摘要，复测消息 + 63 ≤ 8,000
            Note over S: 验证通过后才尝试保存检查点
        end
    end
```

读代码时关注三个细节。

1. **组织材料。** 保留顺序、角色、正文、轮次、工具名和调用 ID，省略 `raw_message`。所有记录作为一份 JSON 数据交给模型，历史工具结果不会被回放成新工具调用。真实应用还要按业务要求过滤敏感内容。
2. **限制输入。** 计量的是实际交给 `generate_text()` 的两条消息，包含提示词和 JSON 格式开销。预算刚好相等时允许调用。超出时保留全部原文，交给策略决定如何分批。
3. **检查输出。** `max_tokens` 限制这一份正文。适配器检查结束原因、工具调用和空正文。压缩器只返回一条临时背景消息。策略给它加上背景标签后，再检查摘要是否变短、整体是否仍在对话预算内。

下面的函数只使用项目中的统一摘要器和模拟模型。按 A～E 拼接练习文件时，E 块末尾会调用它。也可以直接在 `agent-harness` 下运行 `../.venv/bin/python -m unittest tests.context.summary.test_context_compressor -v`，无需完成存储与窗口练习。

```python
def check_adapter() -> None:
    # 只替换模型边界，压缩器、消息拼装和预算判断都运行真实代码。
    model = Mock(spec=Model)
    model.meter = Mock(spec=TokenMeter)
    model.meter.count.return_value = 200
    model.generate_text.return_value = "旧问题已解决。"
    compressor = ContextCompressor(model, input_budget=200)
    material = (
        background("S1"),
        Message("user", "查磁盘", turn_id="t2"),
        *tool_pair("t2"),
        Message("assistant", "剩余 10 GB", turn_id="t2"),
    )
    result = compressor.summarize(material, max_tokens=100)
    assert result == Message("user", "旧问题已解决。")
    sent = model.generate_text.call_args.args[0]
    model.meter.count.assert_called_once_with(sent)
    assert [m.role for m in sent] == ["system", "user"]
    assert "raw_message" not in sent[1].text
    assert model.generate_text.call_args.kwargs == {"max_tokens": 100}
    model.decide.assert_not_called()

    # 第二次超出 1 Token，请求总数应仍为 1。
    model.meter.count.return_value = 201
    try:
        compressor.summarize(material, max_tokens=100)
    except ValueError as exc:
        assert "201" in str(exc)
    else:
        raise AssertionError("超预算时应停止生成")
    model.generate_text.assert_called_once()
    print("统一摘要器的请求构造与预算检查通过")
```

[适配器回放测试](../tests/models/test_deepseek_loop.py) 还会检查 DeepSeek 的真实请求参数。即使对话开启了本地工具和联网搜索，摘要请求仍省略全部工具。若收到 `length` 或异常工具调用，适配器会抛出异常，策略应保留旧检查点。

示例摘要可以写成“用户希望自己手写 Python Agent。已完成 SQLite 按轮保存。t2 查询得到 10 GB 可用空间，属于当时的观测。下一步验证摘要跨进程复用。”如果以后用户问的是**现在**还有多少空间，应重新调用工具。精确日志、原文和较大的工具输出留在原会话，必要时用 `session.turn_messages(turn_id)` 或 `session.tool_result(call_id)` 取回。

<a id="tests"></a>

## 6. 第四步，证明同一段历史没有反复送给摘要模型

### E · 临时 SQLite、固定计量器和假模型

这里用真实的 `SlidingWindow` 和 `SQLiteSessionStore`。测试替换两处不确定性。每条消息收 10 个单位，假摘要器只返回 S1、S2。单独用 `Mock` 验证 D 块的请求构造。测试不会创建真实客户端，也不会访问默认会话数据库。

```python
class DemoMeter:
    def count(self, messages):
        return 10 * len(messages)

    def count_payload(self, payload):
        return len(json.dumps(payload, ensure_ascii=False))

    def text_tokens(self, text):
        return len(text)


class RecordingCompressor:
    def __init__(self):
        self.calls = []

    def summarize(self, older, *, max_tokens):
        self.calls.append(older)
        return Message("user", f"S{len(self.calls)}")


def tool_pair(tid: str) -> History:
    # 模拟串行引擎中的 assistant 请求和 tool 结果，保留可回传的原始请求。
    call_id = "call-" + tid
    raw = json.dumps({
        "role": "assistant",
        "tool_calls": [{"id": call_id, "type": "function",
                        "function": {"name": "disk", "arguments": "{}"}}],
    })
    return (
        Message("assistant", "{}", call_id, "disk", raw, turn_id=tid),
        Message("tool", "10 GB", call_id, "disk", turn_id=tid),
    )


def check_lab(path: Path) -> None:
    sid = "lab"
    meter = DemoMeter()
    writer = RecordingCompressor()
    source = SessionManager.new(sid)
    source.append(Message("system", "保留系统约束"))
    for tid in ("t1", "t2", "t3"):
        source.append(Message("user", "问题 " + tid, turn_id=tid))
        if tid == "t2":
            for item in tool_pair(tid):
                source.append(item)
        source.append(Message("assistant", "回答 " + tid, turn_id=tid))

    # 完成过的三轮已经落库。当前提问尚未落库，和 engine.run 一样。
    with SQLiteSessionStore(path) as messages:
        messages.save(source)
    source.append(Message("user", "问题 t4", turn_id="t4"))
    original = source.snapshot()

    with closing(sqlite3.connect(path)) as db:
        cache = SummaryStore(db, "lab-v1")
        manager = SummaryExercise(meter, writer, cache, message_limit=90, summary_cap=20)
        wide = SummaryExercise(meter, writer, cache, message_limit=100, summary_cap=20)
        assert wide.build(source) == original
        assert not writer.calls   # 没超预算时，连第一次摘要也不需要
        first = manager.build(source)
        assert writer.calls == [original[1:7]]
        assert first == original[:1] + (background("S1"),) + original[7:]
        assert source.snapshot() == original
        assert manager.build(source) == first
        old = cache.load(sid)
        assert old and old.stop == 7 and old.version == 1
        assert len(writer.calls) == 1
        print("第一次压缩与重复构建通过，stop=7，调用次数=1")

    # 关闭后重开两个连接，模拟进程重启。原来的 t4 尚未提交，重新追加问题。
    with SQLiteSessionStore(path) as messages:
        session = messages.load(sid)
        assert session and session.message_count == 9
        session.append(original[-1])

    with closing(sqlite3.connect(path)) as db:
        cache = SummaryStore(db, "lab-v1")
        manager = SummaryExercise(meter, writer, cache, message_limit=90, summary_cap=20)
        assert manager.build(session) == first
        for item in tool_pair("t4"):
            session.append(item)
        assert manager.build(session)[-2:] == tool_pair("t4")
        assert len(writer.calls) == 1
        print("恢复会话与 t4 工具回传通过，调用次数=1")

        # 完成并保存 t4，模拟退出上一个 sessions.open()。
        session.append(Message("assistant", "回答 t4", turn_id="t4"))
        with SQLiteSessionStore(path) as messages:
            messages.save_turn(sid, "t4", session.turn_messages("t4"),
                               expected_position=9)
        session.append(Message("user", "问题 t5", turn_id="t5"))
        assert meter.count(manager.build(session)) == 90
        assert len(writer.calls) == 1
        for item in tool_pair("t5"):
            session.append(item)

        # 第二次压缩先模拟失败。失败的调用不应该修改摘要记录。
        bad = Mock()
        bad.summarize.side_effect = TimeoutError("模拟摘要超时")
        broken = SummaryExercise(meter, bad, cache, message_limit=90, summary_cap=20)
        try:
            broken.build(session)
        except TimeoutError:
            assert cache.load(sid) == old
        else:
            raise AssertionError("应向上报告超时")

        # 再用正常摘要器。第二次只收到 S1、t3、t4。
        result = manager.build(session)
        h = session.snapshot()
        assert writer.calls[1] == (background("S1"),) + h[7:13]
        assert result == h[:1] + (background("S2"),) + h[13:]
        assert meter.count(result) == 50 and len(writer.calls) == 2
        latest = cache.load(sid)
        assert latest and latest.stop == 13 and latest.version == 2
        assert cache.load("another-session") is None
        assert SummaryStore(db, "lab-v2").load(sid) is None
        print("增量压缩与失败恢复通过，stop=13，成功调用次数=2")

        # 模拟另一个工作进程持有旧版本。迟到的结果不能覆盖已经生效的 S2。
        try:
            cache.save(sid, old, h[:13], "迟到的摘要")
        except SummaryConflict:
            assert cache.load(sid) == latest
        else:
            raise AssertionError("应拦截旧版本覆盖")

        # 当前轮和系统共四条，至少需要 40。再压缩旧历史也救不了它。
        try:
            tiny = SummaryExercise(meter, writer, cache, message_limit=39, summary_cap=20)
            tiny.build(session)
        except ValueError as exc:
            assert "当前轮" in str(exc) and len(writer.calls) == 2
        else:
            raise AssertionError("不能丢弃当前轮")
        print("过期写入、会话隔离、当前轮超限检查通过")


if __name__ == "__main__":
    from tests.sqlite_fixture import prepare_database

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "lab.sqlite3"
        prepare_database(path)  # 仅准备实验数据库，复用正式的 sql/schema.sql
        check_lab(path)
    check_adapter()
```

从仓库根目录运行下面的命令。第一次同步依赖可能需要下载，测试本身无需密钥。不要加 `-O`，它会关闭示例中的 `assert`。

```sh
cd agent-harness
../.venv/bin/python compressor_lab.py
../.venv/bin/python -m agent_harness.context.window
../.venv/bin/python -m unittest discover -s tests -v
```

练习文件的预期输出如下。表中的两次统计对应成功的主流程，故意注入的超时由单独的 `bad` 对象记录。线上监控应把失败的请求也统计进去。

```text
第一次压缩与重复构建通过，stop=7，调用次数=1
恢复会话与 t4 工具回传通过，调用次数=1
增量压缩与失败恢复通过，stop=13，成功调用次数=2
过期写入、会话隔离、当前轮超限检查通过
统一摘要器的请求构造与预算检查通过
```


<a id="wire"></a>

## 7. 第五步，接到 run_from_config()

### F · 使用已接好的策略选择入口

[引擎](../src/agent_harness/engine.py) 只依赖 [ContextManager](../src/agent_harness/context/manager.py)。请在项目的 [SummaryStrategy](../src/agent_harness/context/summary/strategy.py) 中保留现有构造方法和 `open()`。完成自己的 `build()` 后再切换配置。独立的 `compressor_lab.py` 仅用于离线练习，引擎不会导入它。

```toml
[context]
strategy = "summary"
threshold_ratio = 0.8
retain_ratio = 0.2
summary_cap = 192
```

把 [application.toml](../config/application.toml) 中现有的 `strategy` 改为 `"summary"` 即可，无需再定义第二个配置表。切回 `"sliding_window"` 就能继续运行现有窗口。摘要存储已实现，增量选取逻辑保留给你手写。

启动时，[模型工厂](../src/agent_harness/models/factory.py) 按 `model.provider` 选择适配器。[ContextManager.open()](../src/agent_harness/context/manager.py) 仅在摘要模式下创建 `ContextCompressor(model, input_budget=settings.summary_input_budget, summary_cap=settings.context.summary_cap)`。创建对象时不会发出请求。

[DeepSeekModel](../src/agent_harness/models/deepseek.py) 的 `decide()` 和 `generate_text()` 复用 `_request()`。前者依照配置声明工具，后者只返回完整文本。[OpenAIModel](../src/agent_harness/models/openai_adapter.py) 已提供同样的接口，实际 SDK 请求留作手写练习。

`SummaryStrategy.open(compressor, settings, tool_tokens=tool_tokens)` 按会话配置选择摘要存储。模型标识与策略版本共同区分检查点。SQLite 开启自动保存时，摘要与原文共用已初始化的数据库文件，各自持有连接，退出后关闭。内存会话或关闭自动保存时，`MemorySummaryStore` 在本次任务的字典中保留摘要，无需创建临时表。

每次普通模型请求之前，`ContextManager.build()` 将本次输入交给选中的策略。完成[增量摘要流程](#summary-flow)后，摘要策略会复用 `SlidingWindow.split()` 切分尚未覆盖的已完成问答。实际接入摘要模型会产生额外请求，`max_steps` 只统计正常的模型决策。请单独考虑摘要调用的时间和费用，先运行离线测试。

### 接入后如何观察

先看下列四个值，避免直接打印用户原文、工具结果或密钥。可以在 C 块的对应位置设置断点，不依赖某次模型恰好生成相同的句子。

| 断点 | 看哪个值 | 第 1.3 节固定预算实验最后一次请求的预期 |
| --- | --- | --- |
| 读取检查点后 | `old.stop` 和 `old.version` | 7 和 1 |
| 切分完成后 | `[m.turn_id for m in delta]` | t3 两条、t4 四条 |
| 保存前 | `new_stop` 和 `self.meter.count(result)` | 13 和 50，使用练习计量器 |
| `model.decide` 前 | `len(request_history)` 和 `history.message_count` | 请求 5 条，原会话 16 条 |

要核实持久化进度，可以在**练习数据库**执行以下只读查询。`length(summary)` 返回文本字符数，Token 仍要用计量器测。临时实验库会在 E 块结束时自动删除，想查它可以在退出 `TemporaryDirectory` 前打断点。

```sql
SELECT s.session_id, s.policy, s.version, s.stop, length(s.summary) AS chars,
       (SELECT count(*) FROM messages m WHERE m.session_id = s.session_id) AS saved
FROM context_summaries s
ORDER BY s.session_id, s.policy;
```

## 8. 写完之后，怎样判断设计够不够用？

### 哪些开销真正减少了？

| 工作 | 这版做法 | 还能怎样优化 |
| --- | --- | --- |
| 反复向模型发送全部旧原文 | 主请求只用一份有效摘要和未覆盖的消息 | 对实际的 `usage.prompt_tokens` 做前后对照，另统计摘要输入和输出成本 |
| 摘要模型调用次数 | 可见消息与工具定义合计低于阈值时直接复用。达到阈值且有新增 `older` 时才需要生成摘要 | 增大压缩后留给未来消息的余量，观察每十次决策触发了几次摘要 |
| 扫描原始历史 | 本版仍读完整快照，检查轮次并计算前缀指纹，耗时随历史增长 | 在追加写的数据库中维护不可变会话版本或分段校验值，再用 `snapshot(stop)` 取尾部。先明确系统头和当前轮位置 |
| 可见窗口分词 | 正常路径计量一次，超限后 `SlidingWindow.split()` 会反复计量不同长度的后缀 | 先按轮缓存近似成本来找候选切点，再对最终请求计量。单轮估值直接相加可能有误差 |
| 两个进程同时压缩 | 短事务阻止过期写入，保留胜出的版本 | 两个辅助请求仍可能都产生费用。需要限制重复调用时，可按会话和策略串行调度，或使用有过期时间的任务租约 |

### 五个常见故障

1. **每次都在压缩相同的数据。** 先检查 `session_id` 和 `policy` 是否稳定，再确认计量对象是 `visible`。如果每次先计量完整历史，已被覆盖的原文会持续触发压力。
2. **模型突然忘了关键信息。** 摘要是有损的。保留原始记录和事实来源，只将确实需要的轮次取回并计入当前预算。摘要里把用户要求、工具观测和助手猜测分开。对高价值字段单独做事实回归测试。
3. **最新工具结果本身超过预算。** 保持调用请求与结果配对。先在请求副本中缩短超大的结果并提供按需读取原文的途径，或换更大的窗口。不要通过重新执行有副作用的工具来找回同一份结果。
4. **一次要补做几百轮摘要，辅助请求也放不下。** D 块会在发送前拒绝。后续练习可把 `delta` 按完整轮次分成若干批，逐批验证“旧摘要 + 这一批 + 指令”能放下。每批成功后只提交该批的新位置，失败时从最后一个已提交位置继续。同一轮本身就超长时要另行处理，切忌无限重试。
5. **出现 SummaryConflict。** 先结束过期操作，再重载会话和摘要。若仅是另一请求先完成，用胜出的版本重新构建。如果原文被编辑、清空或回滚，确认有效来源后废弃旧版本并重建。不要直接重跑整个 `run()`，工具可能已经执行。

### 第一阶段的验收练习

把 t4 的工具结果从短文本改成长文本，换成 [create_token_meter()](../src/agent_harness/context/token_meter/factory.py) 重新测量。第 1.3 节的固定数值此时不再适用。分别记录压缩前后主请求的本地估计、辅助请求的实际用量和摘要调用次数。检查以下四条约束。

- 每次成功返回的请求都满足 `meter.count(request_history) + tool_tokens <= threshold_tokens`。
- 系统消息和当前轮完整，历史工具请求与结果成对，旧摘要始终最多一份。
- 同一前缀在相同策略下重复构建时，摘要位置保持不变，辅助模型调用次数不增加。
- 增量摘要失败时，原始消息、上次有效摘要和位置都保留。真实摘要的事实准确性要另外核对，离线结构测试无法替代这一项。

<a id="long-turn"></a>

## 9. 当前轮比输入预算还长，压缩哪里？

**同一次用户提问可以触发多次模型决策。** 一轮（turn）从用户提问开始，到最终回答结束。期间每次请求模型做决策算一步（step）。模型选择调用工具时，引擎把调用和结果追加到同一个 `turn_id`，下一步又要把它们交给模型。

先算一个下限。若要求当前轮完整保留，即使移走所有旧问答和旧摘要，对话请求也至少需要 `meter.count(system + current) + tool_tokens`。这个值已经超限时，继续缩小 `recent` 或反复总结旧历史都无济于事。

### 9.1 沿用 M15，跟踪四次工具调用

接着[第 15 条消息的测试](../tests/context/test_boundaries.py)往下推演。M1～M14 是七轮旧问答，先假设它们已全部移出请求。M15 是新提问，M16～M23 与它同属 t8。下表按便于手算的模拟 Token 计价，最后一列已加系统指令 200 和工具定义 63。工具定义只计一次，工具调用参数和返回值按消息另计。

| 此时追加的消息 | 角色和内容 | 新增 Token | 本轮累计 | 最小对话输入 |
| --- | --- | ---: | ---: | ---: |
| M15 | 用户要求分析项目性能 | 50 | 50 | 313 |
| M16、M17 | 助手查目录，工具返回目录树 | 50 + 1,000 | 1,100 | 1,363 |
| M18、M19 | 助手读 `engine.py`，工具返回源码 | 50 + 3,000 | 4,150 | 4,413 |
| M20、M21 | 助手查数据库，工具返回表结构 | 50 + 4,000 | 8,200 | **8,463** |
| M22、M23 | 助手查运行日志，工具返回日志 | 50 + 5,000 | 13,250 | **13,513** |

按[教学配置](../config/application.toml)和[预算公式](../src/agent_harness/config/settings.py)，窗口为 10,000，输出预留 1,024，输入阈值为 `min(10,000 × 0.8, 10,000 − 1,024) = 8,000`。本地压缩阈值和模型窗口分别决定何时干预、请求能否装下。

- **M21 返回后**，8,463 已超过本地阈值，但加上输出预留仍能放进 10,000 的窗口。项目当前的 [SlidingWindow.build()](../src/agent_harness/context/window.py) 会在下一次决策前抛出 `ValueError`，所以这条路径到不了 M22。
- **M23 用作独立的超长快照**，用于比较其他策略。13,513 已超过整个窗口，哪怕不预留输出也装不下。下面用这份快照定位可压缩的步骤。

<a id="harness-long-turn"></a>

### 9.2 DeepSeek Harness 会压缩正在进行的这一轮吗？

**会。** 这里查的是开源客户端 [DeepSeek Harness 的提交 e018ed8](https://github.com/deepseek-ai/deepseek-harness/commit/e018ed8b99eca2bef24dcd5299146e4e9ab002c4)。以下工作由 Harness 插件完成。直接调用 Chat Completions 时，自己的引擎仍需管理每次发送的消息。

在 M23 刚返回、模型还没进行下一次决策时，先找出哪一步的结果尚未读过。判断依据是会话事件顺序。M21 后面已经有有效助手消息 M22，M23 后面还没有。这里的“读过”只说明模型有过下一次响应机会，无法证明它理解了结果中的每个细节。

```text
同一轮 t8     M15  M16 M17  M18 M19  M20 M21  │  M22 M23
             提问  查目录    读源码    查表结构   │  查日志
常规压缩      └────── 可纳入检查点的部分 ───────┘  └─ 最新未读步骤 ─┘
下一次请求    system + 检查点（目标、已查内容、待办）+ M22 调用 + M23 结果
```

上图忽略旧历史，假设工具都已返回且未额外保留尾部。压缩可以覆盖 M15 的原始提问，因此检查点要能交代任务目标。M22 和 M23 必须一起保留或一起替换。保留工具消息的结构，也允许修剪插件先缩短其中的超长文本。

| 顺序 | 源码入口 | 读源码时关注的问题 |
| --- | --- | --- |
| 1. 何时检查 | [`agent/pre-step`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/index.ts#L192-L228) · [`compactPressure()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/index.ts#L418-L486) | 每一步发请求前测量可见内容。达到阈值且启用了修剪插件，就先修剪再测量。低于阈值时省去摘要请求。 |
| 2. 怎样缩短工具文本 | [`pruneContent()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-tool-result-pruner/src/index.ts#L85-L126) · [`pruneSession()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-tool-result-pruner/src/index.ts#L142-L181) | 按字符保留首尾并标注省略位置。追加替换事件，引用原始事件。日志仍有原文，模型看到的内容可能更短。 |
| 3. 选区在哪里结束 | [`unreadStepIndex()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/region.ts#L154-L165) · [`selectCompactableRange()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/region.ts#L167-L233) | 常规路径传 `keepUnread=true`。跳过开头的系统节点，保留未答输入和最新未读工具步骤。移动切点时检查调用与结果配对，不要求切点恰好落在两次提问之间。 |
| 4. 哪些内容以原文保留 | [配置和检查点格式](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/README.zh.md#L70-L96) · [`recentMessages()`](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/recent-messages.ts#L131-L160) | 默认 `retainTail=false`，检查点可在摘要旁按预算引用近期对话和工具步骤的文本。设为 `true` 时，常规压缩会保留一段原始消息，和第 2 节的做法更接近。 |
| 5. 服务端拒绝后怎么办 | [溢出选区](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/index.ts#L355-L371) · [恢复与重试](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/index.ts#L245-L300) | 确认上下文溢出时，绕过常规阈值，设置 `retainTokens=0`、`keepUnread=false`。此时 M22 和 M23 也可能一起进入摘要。 |

### 9.3 把常规压缩和溢出恢复连起来

下图只画已启用自动压缩、模型路由不变的正常决策路径和服务端上下文溢出路径。模型切换、手动 `/compact` 和输出截断另有处理规则。

```mermaid
flowchart TD
    A["下一步决策前测量可见内容"] --> B{"达到压力阈值？"}
    B -->|否| R["请求对话模型"]
    B -->|是| C["若有修剪插件，缩短过长结果并复测"]
    C --> D{"仍有压力且可安全摘要？"}
    D -->|否| R
    D -->|是| E["保护最新未读步骤<br/>摘要已处理部分并复测"]
    E -->|成功| R
    E -->|常规压缩失败| W["记录警告，继续本轮"]
    W --> R
    R --> F{"本次请求结果"}
    F -->|最终回答| Z["结束本轮"]
    F -->|工具请求| T["执行工具，追加请求与结果"]
    T --> A
    F -->|确认上下文溢出| G{"还有重试次数？"}
    G -->|否| X["保留原错误"]
    G -->|是| H["尝试修剪并扩大压缩范围<br/>允许覆盖最新工具步骤"]
    H --> I{"可见内容发生替换？"}
    I -->|否| X
    I -->|是| J["消耗一次重试，重新构造请求"]
    J --> R
```

这里有两个值得打断点的区别。

- **常规压力检查**中，没有安全选区时，同一模型的普通步骤可以继续。压缩后仍有压力时，内部函数会抛错，外层 [`agent/pre-step` 监听器](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/compaction/compaction-basic/src/index.ts#L192-L228) 会记录警告并继续。第 1.2 节采用更保守的本地策略，预算不满足就停止。
- **服务端确认上下文溢出**后，默认最多重试一次。代码比较 `surface.replaceGeneration` 的前后值。只要修剪已替换可见内容，即使后续摘要失败，仍可能有重试依据。没有替换就保留原错误。重发的是模型请求，已经执行过的工具无需重跑。

### 9.4 如果第一条用户消息就有 50,000 Token 呢？

假设窗口只有 10,000，用户第一次就粘贴了 50,000 Token 的日志。此时既没有助手响应，也没有工具结果，`selectCompactableRange()` 找不到已回答的历史。把整份日志再交给同一窗口的摘要模型也会遇到输入限制。

先保留用户的任务和约束，再单独处理材料。定位某个错误时，把日志存成可读取的文件，按错误码搜索并取回附近行。需要检查全文时，分块逐段处理，记录每块的行号和结论，再合并并核对覆盖范围。如果连任务指令本身都放不下，应明确提示缩短输入或选择更大的窗口。

<a id="long-turn-plan"></a>

## 10. agent-harness 的三个演进阶段

下面是本项目的练习路线。当前默认策略为 `sliding_window`，`SummaryStrategy.build()` 留给你手写，`ToolResultPruner` 已有协议定义。可以按下面的顺序逐步增加能力，每一阶段都用第 9 节的消息验证。

```mermaid
flowchart TD
    A["读取 Session 快照，核对旧摘要"] --> B{"可见消息 + 工具定义<br/>达到阈值？"}
    B -->|否| M["返回请求快照"]
    B -->|是| C["阶段二 · 优先修剪过长工具结果<br/>只处理请求副本并复测"]
    C -->|低于阈值| M
    C -->|仍有压力| D{"系统消息 + 当前轮 + 工具定义<br/>超过阈值？"}
    D -->|否| E["阶段一 · 只压缩已完成问答<br/>复用旧摘要或合并新增原文"]
    D -->|是| F{"阶段三 · 有已处理的完整工具步骤？"}
    F -->|是| G["生成或更新本轮临时摘要<br/>保留提问和最新工具步骤"]
    G --> E
    F -->|否| X["停止请求，提示分块或缩小输入"]
    E --> H{"摘要有效且最终输入符合预算？"}
    H -->|是| I["有新增历史摘要时才保存检查点"]
    H -->|否| X
    I --> M
```

**开发顺序和运行顺序不同。** 先写历史摘要，方便验证位置和复用逻辑。等修剪器接入之后，运行时优先尝试无需调用模型的修剪。若阶段三尚未实现，必要消息超限就停止，保留原始会话和旧检查点。

### 阶段一 · 用 `turn_id` 管理已完成的问答

继续使用 [`boundaries()`](../src/agent_harness/context/window.py) 和 [`SummaryStrategy.build()`](../src/agent_harness/context/summary/strategy.py)。`first` 与 `current_start` 来自原始快照，`stop` 来自通过校验的检查点，没有检查点时取 `first`。下面各项都是消息元组，没有摘要时 `previous = ()`。

```text
system   = history[:first]               保留系统指令
previous = 上一份带背景标签的摘要元组
pending  = history[stop:current_start]   只把这段交给 split
current  = history[current_start:]       保留本轮提问、工具调用及结果

压缩前    input_messages = system + previous + pending + current
压缩后    input_messages = system + summary  + recent  + current
```

用 M1～M15 复习。没有系统前缀时，`stop=8`、`current_start=14`。若移出 M9、M10，摘要器只读 S1 和这两条消息，得到 S2。最终发出 `S2 + M11～M14 + M15`，保存时传入原始 `history[:10]`。没有新增 `older` 就不调用摘要器，只有最终计量通过才能返回。

**验收**　重复构建同一快照，检查 `stop=10` 且摘要调用累计仍为一次。再模拟 M21 的 8,463 Token，确认在生成无用的历史摘要前停止。若必要输入恰好 8,000，且不再需要其他内容，则可以发送。

### 阶段二 · 先缩短单条过大的工具结果

沿用 [`ToolResultPruner.prune()`](../src/agent_harness/context/pruner.py) 协议。它接受消息和单条结果的字符上限，返回处理后的消息元组与被修剪的 `call_id` 元组。可以把实现放入 `context/pruning/tool_result_pruner.py`，保留原协议作为调用入口。

1. 只修改请求副本中的工具正文。保留首尾和明确的省略标记，标记也占字符额度。保留原来的 `call_id`、`tool_name`、`turn_id` 和消息顺序。
2. 字符额度仅控制预览长度。重新对整份请求计量，再加一次工具定义开销。低于阈值时跳过摘要。使用原始快照计算检查点指纹，避免把临时预览当成会话原文。
3. 给模型提供按会话、轮次和调用 ID 补读结果的途径。若关键错误在省略部分，先在原文中定位错误码，再读取附近行。已产生副作用的工具不能靠重复执行来补读。

**验收**　假设 M23 快照中四个结果的预览各占 1,000 Token，则总输入为 `200 + 63 + 50 + 4 × (50 + 1,000) = 4,513`。应直接发送，摘要调用为零。把唯一错误码放到 M23 中间，确认预览标明省略位置，原始快照仍能找到错误码。若只省下 4,000 Token，输入还有 9,513，继续判断能否压缩本轮步骤。

### 阶段三 · 在一个 `turn_id` 内按步骤压缩

保留 `boundaries()` 对整轮的划分，再在 `current` 内找工具步骤边界。项目当前按顺序执行本地工具，每次请求与结果须按 `call_id` 成对。为了方便核查用户目标，建议本项目始终保留原始提问。这里比第 9 节的 Harness 选区多保护了 M15。

```text
question     M15            用户原始任务
processed    M16～M21       已有后续助手响应的三组调用和结果
latest       M22、M23       等待模型读取的最新工具步骤

压缩前    system + 历史上下文 + question + processed    + latest
压缩后    system + 历史上下文 + question + step_summary + latest
```

历史上下文沿用阶段一的 `previous + pending` 或 `summary + recent`。`step_summary` 只记录本轮进度，包含已查证事实、工具来源和待办。例如“已查看目录、引擎和表结构，尚未核对运行日志。下一步检查慢查询记录”。不要让摘要声称已经读过 M23。

**怎样避免反复压缩同一步？** 在本次 `run()` 的内存中记录 `turn_id`、已覆盖到的完整工具步骤和临时摘要。假设 M23 后又新增 M24 调用与 M25 结果，M22、M23 此时才成为可合并的旧步骤。再次需要压缩时，只合并上一次临时摘要与 M22、M23，保留 M24、M25。没有新增可合并步骤就停止重复摘要。

**为什么暂时不推进 SQLite 的 `stop`？** [`SessionManager.open()`](../src/agent_harness/session/manager.py) 在成功退出会话时按轮保存，[`SummaryStore._check_saved_messages()`](../src/agent_harness/session/summary_store.py) 会核对检查点覆盖的原始消息是否已落库。本轮尚未提交，直接把持久检查点推进到 M21 会触发冲突。临时摘要只参与组装请求，本轮结束后释放。后续提问再按已保存的完整原文推进历史检查点。

**验收**　单独测试步骤压缩，沿用未经修剪的 M23 快照，暂不带旧历史。假设本轮临时摘要含标签占 150 Token，输入应为 `200 + 63 + 50 + 150 + 50 + 5,000 = 5,513`。检查 M15 只出现一次、M22 与 M23 成对、本轮临时摘要没有覆盖持久检查点。若最新步骤本身仍然放不下，先缩小工具返回范围或分块读取，不丢弃当前问题。

### 复习时用这三道题自测

| 场景 | 先看哪个值 | 预期处理 |
| --- | --- | --- |
| 旧对话很多，当前提问很短 | `stop` 与 `current_start` | 只增量摘要尚未覆盖的完整历史问答 |
| 一次查询返回十万行日志 | 单条工具结果的正文长度和 `call_id` | 先做可补读的预览，再对实际请求计量 |
| 每条结果都不大，但同一轮连续调用很多次 | 最新未读步骤与已处理步骤的分界 | 合并本轮早期步骤，保留任务与最新工具对 |

完成这三阶段后，再单独接入服务端溢出恢复。模拟第一次请求返回上下文溢出，验证只有输入发生有效替换才允许有限重试，工具执行次数保持不变。若输入未变，立即返回原错误。

继续阅读 [DeepSeek Harness 上下文管理](deepseek-harness-context.md)、[Token 计量](token-meter.md) 和 [SQLite 会话按轮保存](python-session-manager.md#save-turn)。
