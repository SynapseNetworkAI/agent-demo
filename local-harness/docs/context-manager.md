# 手写 ContextManager.build() · Token 预算检查与按 turn_id 滑动窗口

[工具调用流程](#loop) · [预算与策略流程图](#budget-flow) · [增量摘要流程图](context-compressor.md#summary-flow) · [手写实现](#build) · [跑数字示例](#demo) · [接回引擎](#wire) · [离线测试](#test) · [对照 DeepSeek Harness 和 Claude Code](#compare)

**每次调用模型前，从完整会话中选出一份预算内的消息列表。** 举例说，问“查磁盘”时全量历史只有 64 Token。工具执行后，同一次提问的下一次模型请求变成了 113 Token。假设可用于消息的预算为 100，这时要把最早的一整轮移出本次请求，保留当前工具请求与结果。第 5 节可以用本地 DeepSeek 词表重现这个过程。

这是一份手写教程。第一版只写预算检查和连续滑动窗口。第 4、5 节是独立手写实验。第 6 节介绍项目已经接好的统一入口。已有 [SessionManager](python-session-manager.md#turn-id) 仍负责按完整轮次保存历史。

完成窗口切分后，继续[手写 ContextCompressor，增量摘要新移出的完整问答](context-compressor.md)。下一课会用临时 SQLite 数据库验证重复构建、重启复用和摘要失败恢复。

<a id="loop"></a>

## 1. build() 应该放在哪里？

[run_from_config()](../src/agent_harness/engine.py) 在每次任务开始时[算好预算并选定策略](#budget-flow)。进入 `run()` 后，同一次用户提问只生成一个 `turn_id`。每次准备调用 `model.decide()` 时，都要重新构建输入。下图以已启用计量器的默认滑动窗口为例。

```mermaid
sequenceDiagram
    participant E as engine.run
    participant S as Session
    participant C as ContextManager
    participant T as TokenMeter
    participant M as Model
    participant F as 本地工具
    E->>C: ContextManager.open(model, settings)
    C->>T: 计量本次任务的固定工具定义
    T-->>C: tool_tokens
    C->>C: 初始化策略，保存阈值、保留目标和工具开销
    E->>S: 追加 user，分配 t3
    loop 每次模型决策前
        E->>C: build(session)
        C->>S: snapshot()
        S-->>C: 完整有序历史
        C->>T: count(完整历史)
        T-->>C: 估算消息 Token
        opt 消息估值 + tool_tokens ≥ threshold_tokens
            C->>T: 计量系统指令和当前轮
            break 必要消息 + tool_tokens 超过阈值
                C-->>E: 抛出 ValueError，停止本次请求
            end
            C->>C: 按保留目标选择整轮，复测含工具的总输入
        end
        C-->>E: 返回 request_history
        E->>M: decide(request_history)
        alt 返回 Call
            M-->>E: 工具请求 c1
            E->>S: 追加 assistant，t3 / c1
            E->>F: 执行工具
            F-->>E: 返回结果
            E->>S: 追加 tool，t3 / c1，回到循环顶部
        else 返回 Answer
            M-->>E: 最终回答
            E->>S: 追加 assistant，t3，结束循环
        end
    end
```

| 对象 | 你要追踪的值 |
| --- | --- |
| [Session](../src/agent_harness/session/session.py) | `session.snapshot()` 给出会话原文。已有的 `turn_messages(tid)` 适合查看某轮 |
| [TokenMeter](../src/agent_harness/context/token_meter/base.py) | `meter.count(history)` 计量 Message 元组，`meter.count_payload(tools)` 计量工具描述 |
| [ContextManager](../src/agent_harness/context/manager.py) | `build()` 把选择工作交给当前策略，返回一份 `tuple[Message, ...]`，保留会话原文 |
| [Model 协议](../src/agent_harness/contracts.py) | `meter` 提供本地计量，`request_tools()` 提供工具定义，`generate_text()` 生成纯文本，`decide()` 返回 `Call` 或 `Answer` |

**一轮提问可以包含多次模型请求。** `session_id` 在整个对话中不变，`turn_id` 在同一次提问中不变，`call_id` 把单次本地工具请求和结果配成一对。SQLite 的 `position` 用于恢复全局顺序，裁剪时不用为消息重新编号。

## 2. 先算消息预算，再和快照比较

第 2～5 节是固定预算练习，恰好等于预算时直接返回完整快照。项目运行时使用[第 6.3 节的窗口比例配置](#budget-flow)，达到阈值就开始选择窗口。

```text
message_limit = 本地采用的总窗口上限
             - 预留输出
             - 安全余量
             - 本次请求的工具定义估值

练习允许发送的条件为 meter.count(request_history) <= message_limit
```

本次演算沿用 [application.toml](../config/application.toml) 中的 DeepSeek 输出上限和工具定义。8,192 和 2,048 仅用于手算。部署时还要核实所用模型的实际上下文窗口、单独输入上限与输出上限。

| 项目 | Token | 获取方式 |
| --- | ---: | --- |
| 本地总窗口 | 8,192 | 教学上限，方便用小历史触发裁剪 |
| 预留输出 | 1,024 | `settings.model.max_tokens` 是生成上限 |
| 安全余量 | 2,048 | 给消息模板、估值误差和服务端开销留空间 |
| 工具定义 | 63 | 本项目当前本地工具 schema 加内置搜索声明的本地估值 |
| **留给消息** | **5,057** | `8192 - 1024 - 2048 - 63` |

这几项容易算重。

- `system`、历史工具调用和返回值都在消息列表里，已经由 `count()` 计算。请求的 `tools` 字段另外只扣一次。
- [registry.schemas()](../src/agent_harness/tools/registry.py) 提供可发送的工具描述。`registry.tools()` 是本地 Python 函数映射，只交给引擎执行。
- [to_chat_messages()](../src/agent_harness/models/chat_messages.py) 会恢复助手的 `raw_message` 和工具结果的 `tool_call_id`。本地 `turn_id` 不会传给模型。仅对 `msg.text` 分词可能漏掉工具参数、角色和供应商扩展字段。
- 当前计量器对序列化后的数据分词，结果属于估算。收到响应后对照 `usage.prompt_tokens` 检查偏差。它只能用于校准后续请求，不能提前预防本次超限。

第 5 节直接把 **100** 当成已扣除其他开销的消息预算，方便看清临界点。

## 3. 用一张表推导滑动窗口

考虑第二次模型请求前的完整快照。索引是列表下标。最后一轮还没有最终回答，这是合法且常见的状态。

| 下标 | turn_id | role | call_id | 内容 | 预算 100 时 |
| ---: | --- | --- | --- | --- | --- |
| 0 | 无 | system | 无 | 请用中文回答 | 固定保留 |
| 1 | t1 | user | 无 | 我叫小林 | 移出 |
| 2 | t1 | assistant | 无 | 记住了。 | 移出 |
| 3 | t2 | user | 无 | 我在北京 | 保留 |
| 4 | t2 | assistant | 无 | 好的。 | 保留 |
| 5 | t3 | user | 无 | 查磁盘 | 固定保留 |
| 6 | t3 | assistant | c1 | 请求调用 disk | 固定保留 |
| 7 | t3 | tool | c1 | 10 GB | 固定保留 |

每当连续的 `turn_id` 发生变化，记录下新的起点，得到 `starts = [1, 3, 5]`。切片包含左端点，不包含右端点。

```python
system = history[:1]    # 索引 0
oldest = history[1:3]   # t1，索引 1、2
recent = history[3:5]   # t2，索引 3、4
current = history[5:]   # t3，索引 5、6、7
```

```mermaid
flowchart TD
    A["读一次 session.snapshot()"] --> B["定位连续 turn_id 的起点，校验工具配对"]
    B --> C{"全量估值 ≤ 预算？"}
    C -->|"是"| D["返回完整快照"]
    C -->|"否"| E["固定 system 前缀和当前轮，整组重新计量"]
    E --> F{"必要消息 ≤ 预算？"}
    F -->|"否"| X["ContextBudgetError，停止本次模型请求"]
    F -->|"是"| G["selected 先保存必要消息"]
    G --> H{"还有未尝试的较近旧轮次？"}
    H -->|"没有"| R["返回 selected"]
    H -->|"有"| I["candidate = system + 从该轮开始的全部原文"]
    I --> J{"候选窗口 ≤ 预算？"}
    J -->|"是"| K["selected = candidate，继续往前试"]
    K --> H
    J -->|"否"| R
```

| 尝试顺序 | 计量对象 | 估值 | 判断 |
| --- | --- | ---: | --- |
| 1 | `history` | 113 | 超过 100，进入裁剪 |
| 2 | `system + history[5:]` | 73 | 当前轮完整可用 |
| 3 | `system + history[3:]` | 93 | 还能加回 t2 |
| 结束 | `system + history[1:]` 就是全量 | 已知 113 | 不重复分词，返回 93 的候选 |

这叫**连续滑动窗口**。如果 t2 很长，连 t2 都放不下，就保留 t3 和系统前缀。即使 t1 很短也不跨过 t2 去单独保留 t1。这样避免把相隔几轮的问答直接拼接成连续对话。代价是模型暂时看不到被移出的姓名等信息，SQLite 中的原文仍然保留。

<a id="build"></a>

## 4. 手写 ContextManager.build()

### 4.1 对外保留一个 ContextManager，内部组合不同策略

[引擎](../src/agent_harness/engine.py) 只导入 `from agent_harness.context import ContextManager`。一次任务调用一次 `ContextManager.open(model, settings)`，在每次模型决策前调用同一个对象的 `build()`。

| 文件 | 负责的工作 |
| --- | --- |
| [context/manager.py](../src/agent_harness/context/manager.py) | 统一入口 `ContextManager` 根据配置装配策略。`ContextStrategy` 协议约定策略的 `build()` |
| [context/window.py](../src/agent_harness/context/window.py) | `SlidingWindow.build()` 选择近期问答。`split()` 也能被摘要策略复用 |
| [context/summary/strategy.py](../src/agent_harness/context/summary/strategy.py) | `SummaryStrategy` 持有窗口、摘要器和存储，其中 `build()` 留作练习 |
| [context/summary/compressor.py](../src/agent_harness/context/summary/compressor.py) | `ContextCompressor` 约定一批输入怎样生成一份摘要 |
| [context/token_meter/base.py](../src/agent_harness/context/token_meter/base.py) | `TokenMeter` 约定消息、请求体和纯文本的计量方式 |

下面是独立练习。你可以在 `src/agent_harness/context/window_lab.py` 依次写入 4.2～4.4 的三个代码块，练习固定系统头、校验工具配对和保护当前轮。练习类叫 `WindowExercise`，不覆盖项目中的统一入口。第 5、7 节会从该文件导入练习类。

`TokenMeter` 也是协议。`count(self, messages)` 是实例方法。直接写 `TokenMeter.count(history)` 会把 `history` 传给 `self`，缺少 `messages` 参数。在具体类的构造方法里保存 `self.meter = meter` 后，调用 `self.meter.count(history)` 即可。下文的 `message_limit` 是练习用的固定消息上限，构造练习对象时传入。

### 4.2 第一个代码块 · 计算预算并找出轮次起点

写入具体实现文件的开头。用一次遍历记录起点，避免为每个 ID 都调用 `session.turn_messages()` 反复扫描整个列表。

<!-- helpers -->

```python
import json

from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import Message
from agent_harness.session import Session
from agent_harness.session.store import validate_turn

History = tuple[Message, ...]


class ContextBudgetError(ValueError):
    """没有足够空间容纳必要消息，调用者应在发请求前停止。"""


def message_budget(*, window: int, output: int, safety: int, tools: int) -> int:
    """从总窗口中扣除消息列表以外的开销，所有参数的单位都是 Token。"""
    if any(type(n) is not int or n < 0 for n in (window, output, safety, tools)):
        raise ValueError("预算参数必须为非负整数")
    available = window - output - safety - tools
    if available <= 0:
        raise ContextBudgetError(f"可用消息预算为 {available}，请检查预留和工具开销")
    return available


def turn_starts(history: History) -> list[int]:
    """一次扫描原始快照，记录每个连续 turn_id 第一次出现的位置。"""
    starts: list[int] = []
    seen: set[str] = set()
    previous: str | None = None

    for index, msg in enumerate(history):
        # 第一版约定所有系统消息都在开头，数量可以是零条或多条。
        if msg.role == "system":
            if starts:
                raise ValueError("系统消息只能出现在会话开头")
            continue

        tid = msg.turn_id
        if not tid or not tid.strip():
            raise ValueError(f"第 {index} 条消息缺少 turn_id")

        # 同一轮的工具请求、工具结果、最终回答都经过这里，不另开窗口。
        if tid == previous:
            if msg.role == "user":
                raise ValueError("同一个 turn_id 出现了第二个问题")
            continue

        # ID 改变才产生新的切点。不能把 t1、t2、t1 合并或重排。
        if tid in seen or msg.role != "user" or msg.call_id is not None:
            raise ValueError(f"第 {index} 条消息的轮次边界无效")
        starts.append(index)
        seen.add(tid)
        previous = tid

    if not starts:
        raise ValueError("缺少正在处理的用户问题")
    return starts
```

`previous` 只记住上一条对话的 ID。`seen` 用来识别被拆散的轮次。第一版支持零条或多条开头的系统消息，要求其他消息都携带引擎生成的非空 `turn_id`。手工构造历史时也要补齐 ID。遇到没有 ID 的问答、中途插入的系统指令、重复出现的旧 ID，应先检查消息来源，避免猜测分组。

### 4.3 第二个代码块 · 校验历史和当前轮

紧接着写在同一个文件里。这里只读消息。过去的轮次可以调用 [validate_turn()](../src/agent_harness/session/store.py)，它要求末尾已经有最终回答。**当前轮不能直接套用这个校验。** 第一次请求时它可能只有一个 `user`，第二次请求时可能以 `tool` 结束。

<!-- check -->
```python
def check_request(history: History, starts: list[int]) -> None:
    """历史轮次已完成，当前轮次仍在等待模型回答。两者的末尾不同。"""
    # 例：starts=[1, 3, 5]，zip 产生 (1, 3) 和 (3, 5)。
    # 复用项目已有的纯校验函数，它不打开数据库，也不写入消息。
    for left, right in zip(starts, starts[1:]):
        tid = history[left].turn_id
        assert tid is not None  # turn_starts 已检查
        validate_turn(tid, history[left:right])

    # 当前轮已经有 user。剩下只能是零到多对 assistant 请求和 tool 结果。
    # 进入 decide 前，不能只带一条尚未执行的工具请求。
    tail = history[starts[-1] + 1:]
    if len(tail) % 2:
        raise ValueError("当前轮缺少工具结果，或已存在最终回答")
    seen: set[str] = set()
    for i in range(0, len(tail), 2):
        call, result = tail[i], tail[i + 1]
        if (call.role != "assistant" or result.role != "tool"
                or not call.call_id or not call.call_id.strip() or call.call_id in seen
                or call.call_id != result.call_id or call.tool_name != result.tool_name):
            raise ValueError("当前轮工具请求与结果不匹配")
        seen.add(call.call_id)

    # DeepSeek 实际发送的是 raw_message。检查原始调用 ID 与本地消息是否一致。
    # 没有 raw_message 的纯模拟模型仍可搭配测试计量器使用。
    for msg in history:
        if msg.role != "assistant" or not msg.raw_message:
            continue
        raw = json.loads(msg.raw_message)
        if not isinstance(raw, dict) or raw.get("role") != "assistant":
            raise ValueError("原始助手消息格式错误")
        calls = raw.get("tool_calls") or []
        if not calls and msg.call_id is None:
            continue
        if (not msg.call_id or not isinstance(calls, list) or len(calls) != 1
                or not isinstance(calls[0], dict) or calls[0].get("id") != msg.call_id):
            raise ValueError("原始工具调用与本地调用 ID 不一致")
```

当前 [DeepSeekModel](../src/agent_harness/models/deepseek.py) 每步最多返回一次本地调用，工具也串行执行，所以可以按两条一组校验。切换到并行工具之前，需要同步修改引擎、存储和这里的配对规则。模型的服务端搜索记录可以留在助手原始响应中，无需人为添加本地工具消息。

### 4.4 第三个代码块 · 实现 build()

<!-- build -->
```python
class WindowExercise:
    """先保证当前问题和工具记录完整，再保留连续的近期历史。"""

    def __init__(self, meter: TokenMeter, *, message_limit: int) -> None:
        # 独立实验预先扣除了工具开销，同一个对象的上限保持不变。
        if type(message_limit) is not int or message_limit <= 0:
            raise ContextBudgetError("消息预算必须是正整数")
        self.meter = meter
        self.message_limit = message_limit

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History:
        # 1. 第一版只支持原始会话，避免静默丢掉调用者传入的记忆。
        if memories:
            raise NotImplementedError("第一版尚未接入记忆，请使用默认空元组")

        # 2. 只读一次快照。先检查结构，即使全量放得下，也不能发送孤立的工具结果。
        history = session.snapshot()
        starts = turn_starts(history)
        check_request(history, starts)

        # 3. 快速路径。恰好等于预算也允许通过。
        total = self.meter.count(history)
        if total <= self.message_limit:
            return history

        # 4. 固定开头的系统指令和最后一个 turn_id 的全部消息。
        system = history[:starts[0]]
        current = history[starts[-1]:]
        selected = system + current
        required = self.meter.count(selected)
        if required > self.message_limit:
            raise ContextBudgetError(
                f"系统消息和当前轮约需 {required} Token，消息预算只有 {self.message_limit}"
            )

        # 5. 从最近的旧轮次向前尝试。最早起点对应全量，步骤 3 已确认超限。
        # 最后一个起点对应当前轮，步骤 4 已保留，所以只遍历中间的起点。
        for start in reversed(starts[1:-1]):
            candidate = system + history[start:]
            if self.meter.count(candidate) > self.message_limit:
                break  # 保持窗口连续，不跳过较近的一轮去捡更早的消息
            selected = candidate

        # 6. selected 始终是已经整组计量、确认能放下的版本。
        return selected
```

**读循环时只看两个变量。** `selected` 是上一次验证通过的窗口，`candidate` 是下一次要试的窗口。候选超预算时直接 `break`，返回的仍然是此前验证过的版本。

- `starts[1:-1]` 省略已经检查过的首尾。比如 `[1, 3, 5, 9]` 先尝试起点 5，再尝试 3。只有一轮或两轮时，中间为空，循环自然跳过。
- 每次用 `system + history[start:]` 重新构造元组。不要用 `selected + history[start:]`，否则当前问题和工具结果会被重复加入。
- 整组计量会覆盖消息边界、分隔符和 JSON 转义。单条消息的估算值相加不一定等于整个列表的估算值。
- 只有当前轮时，超限通常来自超长用户输入、超大的工具结果或系统前缀。此时移除旧历史已经无效。第一版明确抛错，避免静默截断关键信息。
- `memories` 先保留协议参数。传入非空记忆时显式提示尚未支持，防止漏算，也方便以后接入。

**复杂度。** 分组时顺序遍历消息，校验也会读取原始工具字段。全量能放下时，`build()` 只调用一次 `meter.count()`。超限时反复对候选窗口分词，最坏情况下总处理量可能接近历史长度的平方。先让测试证明每个返回值都在预算内，再考虑缓存或分块估算，最后仍对整组输入复测。

<a id="demo"></a>

## 5. 用本地 DeepSeek 词表跑一遍

这一节只依赖第 4 节。把下面的代码保存为项目根目录下的 `try_context.py`，在 `agent-harness` 目录运行 `../.venv/bin/python try_context.py`。示例使用临时内存会话，不连接模型，不执行真实工具，也不写入现有数据库。

<!-- demo -->

```python
from agent_harness.context.window_lab import WindowExercise, ContextBudgetError
from agent_harness.context.token_meter.deepseek_meter import DeepSeekTokenMeter
from agent_harness.contracts import Message
from agent_harness.session import SessionManager

meter = DeepSeekTokenMeter()  # 读取 model.deepseek.tokenizer_path
session = SessionManager.new("study")

for msg in (
        Message("system", "请用中文回答"),
        Message("user", "我叫小林", turn_id="t1"),
        Message("assistant", "记住了。", turn_id="t1"),
        Message("user", "我在北京", turn_id="t2"),
        Message("assistant", "好的。", turn_id="t2"),
        Message("user", "查磁盘", turn_id="t3"),
):
    session.append(msg)


def show(budget: int) -> None:
    before = session.snapshot()
    try:
        manager = WindowExercise(meter, message_limit=budget)
        chosen = manager.build(session)
        print(budget, meter.count(before), meter.count(chosen),
              [m.turn_id or "system" for m in chosen])
    except ContextBudgetError as exc:
        print(exc)
    assert session.snapshot() == before  # 无论成功还是失败，都没有篡改原始会话


show(100)  # 第一次 decide 之前
raw = ('{"role":"assistant","tool_calls":[{"id":"c1","type":"function",'
       '"function":{"name":"disk","arguments":"{}"}}]}')
session.append(Message("assistant", "{}", "c1", "disk", raw, turn_id="t3"))
session.append(Message("tool", "10 GB", "c1", "disk", turn_id="t3"))
show(100)  # 同一个 turn_id，第二次 decide 之前
show(73)  # 刚好只容纳 system 和 t3
show(72)  # 必要输入也放不下
print("原会话消息数", session.message_count)
```

前三行的数字依次为“本次消息预算、完整历史估值、选中窗口估值”。使用当前项目的 [DeepSeekTokenMeter](../src/agent_harness/context/token_meter/deepseek_meter.py) 和本地词表，输出如下。

```text
100 64 64 ['system', 't1', 't1', 't2', 't2', 't3']
100 113 93 ['system', 't2', 't2', 't3', 't3', 't3']
73 113 73 ['system', 't3', 't3', 't3']
系统消息和当前轮约需 73 Token，消息预算只有 72
原会话消息数 8
```

第 2 行有三个 `t3`，对应用户问题、助手工具请求和本地返回值。第 3 行没有任何旧问答，必要消息仍然完整。第 4 行只差一个 Token，也必须在发出请求前停止。更换词表、消息文本或序列化格式后，估值可能变化，单元测试应通过计量器求边界值。

<a id="wire"></a>

## 6. 接回 engine.py

### 6.1 保留已有循环和 Model 接口

在 [engine.py](../src/agent_harness/engine.py) 的循环中找到下面的分支，原样保留即可。即使同一个 `turn_id` 有多次工具调用，工具执行后的 `continue` 也会回到这个分支。把 `build()` 移到循环前，就会漏算后续工具结果。

```python
if context_manager is not None:
    request_history = context_manager.build(history)
    check_timeout()
else:
    request_history = history.snapshot()

decision = model.decide(request_history)
```

入口通过 `ContextManager.open(model, settings)` 为一次任务初始化策略。引擎只传会话，`run()` 与各策略的 `build()` 都已移除 `token_budget` 参数。省略管理器时沿用完整快照。需要在测试里缩小阈值，可以在创建管理器时指定。

```python
from agent_harness.context import ContextManager

# 假设已准备好 meter 和 session。工具调用返回后，重新传入同一个会话即可。
manager = ContextManager(meter, threshold_tokens=100, retain_tokens=20, tool_tokens=5)
request_history = manager.build(session)
```

### 6.2 工具定义只维护一份

[DeepSeekModel](../src/agent_harness/models/deepseek.py) 和 OpenAI 适配器都已实现 `request_tools()`。下面是 DeepSeek 的版本。

<!-- tools -->
```python
    def request_tools(self) -> list[dict[str, object]]:
        """计量和发送共用一个工具列表构造方法，包含已启用的服务端搜索。"""
        tools = [dict(schema) for schema in self.registry.schemas()]
        if self.config.web_search:
            tools.insert(0, {"type": "deepseek_web_search"})
        return tools
```

在 `_request()` 中，纯文本请求使用空工具列表。

```python
        tools = [] if text_only else self.request_tools()
```

这样计算预算和实际发送时都遵循同一套工具构造规则。下面假设同一次 `run` 的工具列表固定，所以定义开销可以提前算一次。如果以后每次模型决策都会动态路由工具，需要把这部分预算也放回循环，按实际准备发送的列表更新。

<a id="budget-flow"></a>

### 6.3 如何从配置得到预算并选择策略？

在 [config/application.toml](../config/application.toml) 中，`model.provider` 决定调用哪个适配器，`context.strategy` 决定如何选取历史。修改已有字段即可，保留各模型的其他配置。默认使用滑动窗口。请先完成 `SummaryStrategy.build()` 再启用摘要。迁移旧配置时删除 `[context]` 下的 `token_budget` 和 `summary_input_budget`，改为设置比例。

```toml
[model]
provider = "deepseek"  # 也可以选择 openai，实际请求留作手写练习

[model.deepseek]
context_window = 10000
max_tokens = 1024

[context]
strategy = "sliding_window"
threshold_ratio = 0.8
retain_ratio = 0.2
summary_cap = 192
```

`context_window` 是项目设置的本地输入和输出总窗口，10,000 是教学示例值。下图按 [Settings](../src/agent_harness/config/settings.py) 和 [ContextManager.open](../src/agent_harness/context/manager.py) 的计算顺序展开，假设当前模型的工具定义占 63 Token。

```mermaid
flowchart TD
    A["加载 Settings<br/>总窗口 10,000"] --> T["触发比例 0.8<br/>10,000 × 0.8 = 8,000"]
    A --> O["对话输出预留 1,024<br/>10,000 − 1,024 = 8,976"]
    T --> B["取较小值<br/>threshold_tokens = 8,000"]
    O --> B
    A --> R["近期保留比例 0.2<br/>retain_tokens = 2,000"]
    B --> C["ContextManager.open<br/>计量固定工具定义一次<br/>tool_tokens = 63"]
    R --> C
    C --> D{"context.strategy"}
    D -->|sliding_window| S["初始化 SlidingWindow"]
    D -->|summary| H["创建 ContextCompressor<br/>固定 summary_cap = 192<br/>输入 10,000 − 192 = 9,808"]
    H --> P["打开摘要存储<br/>初始化 SummaryStrategy"]
    S --> G["每轮 build 读取当前会话"]
    P -->|build 待手写| G
    G --> I{"可见消息 + 63<br/>≥ 8,000？"}
    I -->|否| M["调用 model.decide"]
    I -->|是| J["按策略处理历史<br/>复测总输入"]
    J -->|总输入 ≤ 8,000| M
    J -->|仍超限| X["报错，停止请求"]
    M -->|Call| F["追加工具请求与结果"]
    F --> G
    M -->|Answer| E["结束本次任务"]
```

| 名称 | 来源 | 默认 DeepSeek 示例 |
| --- | --- | ---: |
| `settings.threshold_tokens` | 窗口乘触发比例，向下取整，与窗口减对话输出上限取较小值 | min(8,000, 8,976) = 8,000 |
| `manager.tool_tokens` | 用模型的计量器统计 `model.request_tools()`，包括已启用的服务端搜索 | 63 |
| `settings.retain_tokens` | 窗口乘保留比例，向下取整 | 2,000 |
| `settings.context.summary_cap` | 独立摘要请求的输出上限 | 192 |
| `settings.summary_input_budget` | 窗口减摘要输出上限，包含摘要指令和材料 | 9,808 |

**哪些值只算一次？** `Settings` 用 `cached_property` 缓存配置推导的结果。每次打开管理器时计量一次本次任务的工具定义。切换模型或更换工具列表时，重新打开管理器。窗口 10,000、对话输出上限 4,096 时，即使触发比例仍为 80%，阈值也会降到 5,904。

**什么时候触发？** 每轮只重新计量当前可见消息，将其与工具定义估值相加。工具调用请求和结果已在消息里，工具定义只加一次。下表把同一份 63 Token 的工具定义用于三次判断。

| 可见消息 | 对话总输入 | 结果 |
| ---: | ---: | --- |
| 7,936 | 7,999 | 低于阈值，直接返回 |
| 7,937 | 8,000 | 恰好达到阈值，进入窗口选择 |
| 7,938 | 8,001 | 超过阈值，必须缩减后再发送 |

7,937 是这个示例中恰好触发处理的消息数量，无需单独配置或传递。最终发送前允许总输入等于 8,000。

**触发后保留什么？** 系统前缀和当前轮必须完整保留。2,000 仅是近期已完成问答的保留目标。例如系统、当前轮共 6,500，工具占 63，滑动窗口可给旧问答的空间最多为 `min(2,000, 8,000 − 6,500 − 63) = 1,437`。实际切分以整轮为单位。

| 策略 | 计量哪份消息 | 达到阈值后怎样处理 |
| --- | --- | --- |
| [滑动窗口（默认）](#loop) | 完整会话快照 | 近期原文最多使用 2,000 和必要消息占用后剩余空间中的较小值。按整轮选择，重新计量后再发送 |
| [增量摘要（手写目标）](context-compressor.md#summary-flow) | 系统前缀、已有摘要、未覆盖的完整问答和当前轮 | 用旧摘要和新增 `older` 生成新摘要，保留 `recent` 原文。带标签的摘要按实际用量计入对话消息预算，复测通过后再更新检查点 |

滑动窗口不会请求摘要模型。摘要模式下的 [9,808 和 192](context-compressor.md#summary-request) 只用于那次独立的纯文本请求。两种模式都由引擎在每次 `decide()` 前调用 `build()`，工具返回后重新计量。

跟着 [run_from_config](../src/agent_harness/engine.py) 走一遍，注意哪些操作只做一次。

| 时机 | 调用 | 作用 |
| --- | --- | --- |
| 每次任务开始 | [create_model](../src/agent_harness/models/factory.py) | 读取已解析的模型配置，返回一个符合 [Model 协议](../src/agent_harness/contracts.py) 的适配器实例 |
| 打开上下文 | `model.meter` | 复用该实例的计量器。DeepSeek 使用本地词表，OpenAI 使用 tiktoken |
| 仅打开摘要策略时 | `ContextCompressor(model, input_budget=...)` | 复用该模型实例创建统一摘要器，此时没有发送模型请求 |
| 需要更新摘要时 | `compressor.summarize(...)` | 检查摘要输入预算，调用同一模型的 `generate_text()`，禁用工具 |
| 每次模型决策前 | `manager.build(session)` | 根据当前会话重新选择输入，包含上一步新增的工具请求和结果 |
| 每次模型决策 | `model.decide(request_history)` | 把模型响应转换为 `Call` 或 `Answer`，循环只处理这两类结果 |

例如从查询磁盘到返回答案，模型先返回一次 `Call`，再返回一次 `Answer`。工厂创建一个适配器，`build()` 和 `decide()` 各执行两次。滑动窗口全程无需创建摘要器。退出 `with` 时，上下文模块会关闭自己打开的存储连接。

```python
from agent_harness.context import ContextManager
from agent_harness.models.factory import create_model

# 在 run_from_config 内，已取得 sessions、settings、registry 和 steps。
model = create_model(registry, settings.model)
with sessions.open(session_id) as session, ContextManager.open(model, settings) as manager:
    return run(
        prompt, model, registry.tools(),
        max_steps=steps, timeout=settings.agent.timeout, session=session,
        context_manager=manager,
    )
```

**没有计量器时要注意预算。** 例如旧的 DeepSeek 配置省略了 `tokenizer_path`，适配器的 `meter` 就是 `None`。此时默认窗口沿用全量快照，无法执行预算检查。摘要策略会在启动时明确报错。单独练习滑动窗口时可用第 6.1 节的构造方式。

对照 [DeepSeekModel](../src/agent_harness/models/deepseek.py) 和 [OpenAIModel](../src/agent_harness/models/openai_adapter.py) 阅读两个适配器。OpenAI 的计量器已接入，实际对话请求和摘要生成仍留作练习。可以先看[两种模型共用同一套测试的例子](../tests/models/test_model_factory.py)，再看[只依赖协议的离线测试](../tests/context/test_context_strategy.py)。

### 6.4 如何确认真的裁剪了？

在 `model.decide(request_history)` 前设置断点，对比 `history.message_count`、`len(request_history)` 和 `[m.turn_id for m in request_history]`。在 `SlidingWindow.build()` 中对比 `total` 和 `self.threshold_tokens`。确认 `total` 已包含 `self.tool_tokens`。

入口日志在任务开始时打印输入阈值、工具定义估值和近期保留目标。DeepSeek 适配器每轮展示实际发送的消息估值，不重复计量工具定义。将消息估值和固定工具估值相加，再和响应的 `usage.prompt_tokens` 对比即可观察估值偏差。

<a id="test"></a>

## 7. 离线单元测试和真实词表回放

将下面的代码保存到 `tests/context/test_context_manager.py`。第 4 节写完就可以先运行，测试直接向 `run()` 传入管理器。前 6 个测试使用可预测的假计量器，便于精确制造边界。最后一个测试使用 [deepseek_disk.json](../tests/fixtures/deepseek_disk.json)、本地 DeepSeek 分词器和模拟 SDK，检查最终传给 SDK 的两次请求。

<!-- tests -->
```python
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openai.types.chat import ChatCompletion

from agent_harness.config import DEFAULT_CONFIG, ModelConfig
from agent_harness.context.window_lab import (
    WindowExercise,
    ContextBudgetError, message_budget, turn_starts,
)
from agent_harness.contracts import Answer, Call, Message
from agent_harness.engine import run
from agent_harness.models.deepseek import DeepSeekModel
from agent_harness.session import SessionManager
from agent_harness.tools.bootstrap import create_default_registry


def session_of(*messages):
    session = SessionManager.new("study")
    for msg in messages:
        session.append(msg)
    return session


def pair(tid, cid):
    # 让本地调用 ID、原始请求、工具结果三者一致。
    raw = json.dumps({"role": "assistant", "tool_calls": [{
        "id": cid, "type": "function",
        "function": {"name": "disk", "arguments": "{}"},
    }]})
    return (
        Message("assistant", "{}", cid, "disk", raw, turn_id=tid),
        Message("tool", "10 GB", cid, "disk", turn_id=tid),
    )


class WindowTests(unittest.TestCase):
    def setUp(self):
        # 用文本长度模拟预算，只验证窗口选择逻辑。下一个测试类再使用真实分词器。
        self.meter = Mock()
        self.meter.count.side_effect = lambda items: sum(len(m.text) for m in items)
        self.system = (Message("system", "S"), Message("system", "P"))
        self.a = (Message("user", "a", turn_id="a"), Message("assistant", "A", turn_id="a"))
        self.b = (Message("user", "b", turn_id="b"), *pair("b", "1"),
                  Message("assistant", "B", turn_id="b"))
        self.now = (Message("user", "c", turn_id="c"),)
        self.history = self.system + self.a + self.b + self.now

    def test_budget_and_full_history(self):
        self.assertEqual(message_budget(window=8192, output=1024, safety=2048, tools=63), 5057)
        with self.assertRaises(ContextBudgetError):
            message_budget(window=80, output=60, safety=10, tools=10)
        with self.assertRaises(ContextBudgetError):
            WindowExercise(self.meter, message_limit=0)
        session = session_of(*self.history)
        self.assertEqual(turn_starts(self.history), [2, 4, 8])
        total = sum(len(m.text) for m in self.history)
        self.assertEqual(WindowExercise(self.meter, message_limit=total).build(session), self.history)
        self.meter.count.assert_called_once_with(self.history)

    def test_whole_turn_or_nothing(self):
        session = session_of(*self.history)
        keep_b = self.system + self.b + self.now
        limit = self.meter.count(keep_b)
        self.assertEqual(WindowExercise(self.meter, message_limit=limit).build(session), keep_b)
        # 少 1 个单位就必须移出整个 b，即使更早、更短的 a 还能放下。
        self.assertEqual(WindowExercise(self.meter, message_limit=limit - 1).build(session),
                         self.system + self.now)
        self.assertEqual(session.snapshot(), self.history)

    def test_current_turn_survives_multiple_tools(self):
        current = self.now + pair("c", "2") + pair("c", "3")
        session = session_of(*self.a, *current)
        limit = self.meter.count(current)
        self.assertEqual(WindowExercise(self.meter, message_limit=limit).build(session), current)
        with self.assertRaises(ContextBudgetError):
            WindowExercise(self.meter, message_limit=limit - 1).build(session)

    def test_invalid_history_even_with_large_budget(self):
        call, result = pair("c", "2")
        cases = (
            (), self.system, (Message("user", "无 ID"),),
            self.now + self.system, self.now + self.now,
            self.a + self.b + self.a[:1], self.now + (call,),
            self.now + (result,), self.now + (call, pair("c", "3")[1]),
            self.now + (call, pair("a", "2")[1]),
        )
        for items in cases:
            with self.subTest(items=items), self.assertRaises(ValueError):
                WindowExercise(self.meter, message_limit=10000).build(session_of(*items))

    def test_required_too_large_stops_before_model(self):
        model = Mock()
        with self.assertRaises(ContextBudgetError):
            run("用户问题已经太长", model, {}, context_manager=WindowExercise(self.meter, message_limit=1))
        model.decide.assert_not_called()

    def test_huge_tool_result_stops_second_request(self):
        model = Mock()
        model.decide.side_effect = [Call("c1", "disk", "{}"), Answer("不应到达")]
        tool = Mock(return_value="x" * 200)
        session = session_of()
        with patch("builtins.print"), self.assertRaises(ContextBudgetError):
            run("查磁盘", model, {"disk": tool}, session=session,
                context_manager=WindowExercise(self.meter, message_limit=100))
        self.assertEqual(model.decide.call_count, 1)
        tool.assert_called_once_with()
        self.assertEqual([m.role for m in session.snapshot()], ["user", "assistant", "tool"])


class DeepSeekReplayTests(unittest.TestCase):
    def test_tool_changes_second_window(self):
        # 复用仓库里的本地词表和两次录制响应，不连接 DeepSeek，也不查真实磁盘。
        cfg = ModelConfig(
            provider="deepseek", model="deepseek-flash", base_url="https://test.invalid",
            api_key_env="OFFLINE_TEST_KEY", timeout=10, max_retries=0, max_tokens=1024,
            temperature=0, thinking=True, web_search=True,
            tokenizer_path=DEFAULT_CONFIG.parent / "tokenizers/deepseek/tokenizer.json",
        )
        rows = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "deepseek_disk.json")
                          .read_text(encoding="utf-8"))
        self.enterContext(patch.dict(os.environ, {"OFFLINE_TEST_KEY": "offline"}))
        self.enterContext(patch("builtins.print"))
        sdk = self.enterContext(patch("agent_harness.models.deepseek.OpenAI"))
        create = sdk.return_value.chat.completions.create
        create.side_effect = [ChatCompletion.model_validate(row) for row in rows]
        model = DeepSeekModel(cfg, create_default_registry())
        meter = model.meter
        assert meter is not None
        tool = Mock(return_value='{"free_gib":1151.11}')
        prompt = "磁盘还剩多少"
        old = (Message("user", "旧问题", turn_id="t1"),
               Message("assistant", "旧回答" * 500, turn_id="t1"))
        session = session_of(*old)

        # 第一轮的输入刚好等于预算。引擎生成的 UUID 不会出现在 API 消息中。
        budget = meter.count((*old, Message("user", prompt, turn_id="preview")))
        run(prompt, model, {"get_disk_space": tool}, session=session, max_steps=2,
            context_manager=WindowExercise(meter, message_limit=budget))

        first, second = [c.kwargs["messages"] for c in create.call_args_list]
        self.assertEqual([m["role"] for m in first], ["user", "assistant", "user"])
        self.assertEqual([m["role"] for m in second], ["user", "assistant", "tool"])
        self.assertEqual(second[1]["tool_calls"][0]["id"], second[2]["tool_call_id"])
        for payload in (first, second):
            self.assertLessEqual(meter.count_payload(payload), budget)
            self.assertTrue(all("turn_id" not in m for m in payload))
        tool.assert_called_once_with()
        self.assertEqual(session.snapshot()[:2], old)
        self.assertEqual(session.message_count, 6)  # 旧问答 2 条 + 本轮 4 条
```

在 `agent-harness` 下分别执行这两条命令。第一条单独跑本章测试，第二条检查整个项目。

```sh
../.venv/bin/python -m unittest tests.context.test_context_manager -v
../.venv/bin/python -m unittest discover -s tests -v
```

| 断点 | 第一次请求 | 工具执行后的第二次请求 |
| --- | --- | --- |
| `test_tool_changes_second_window` 中引擎持有的完整快照 | 旧问题、旧回答、新问题 | 前三条仍在，再追加工具请求、工具结果 |
| `model.decide(request_history)` 实际收到的角色 | user、assistant、user | user、assistant、tool |
| 最终保存依据 | 仍在执行，等待 `Call` | 加上最终回答后共 6 条，旧问答依然存在 |

重点观察 `test_huge_tool_result_stops_second_request`。第一步确实执行过工具，第二步在 `build()` 处报错，模型调用次数停在 1。当前 [SessionManager](python-session-manager.md#save-turn) 在正常退出时按完整问答保存。预算异常传出 `with` 时，本次尚未提交的工具消息可能只留在内存里。外部工具已产生的操作不会因此回滚，不能把重新执行整个任务当成安全重试。

<a id="compare"></a>

## 8. DeepSeek Harness 和 Claude Code 也这样做吗？

**共同点是控制下一次模型请求的上下文规模。** 本章把本地 `turn_id` 作为不可拆分的最小单位，超预算就让最早的整轮退出请求。下面两个项目还会根据内容种类和容量压力选择不同的处理方法。没有证据表明它们都按本章的 `turn_id` 算法切分。

| 对比项 | 本章练习 | DeepSeek Harness 指定版本 | Claude Code 公开资料 |
| --- | --- | --- | --- |
| 何时检查 | 每次 `decide` 前，比较消息估值和预算 | 启用自动压缩时，步骤前检查压力，也有溢出恢复路径 | 接近自动压缩窗口时可压缩，旧版还存在条件触发的分层处理 |
| 如何处理早期内容 | 从本次请求移出整轮，原始会话不变 | 可先修剪超大工具输出，再对较早内容做摘要并保留近期原文 | 旧版分析提到工具输出缩减、细粒度清理和模型摘要。现行文档确认自动摘要 |
| 如何选择边界 | 连续 `turn_id`，整轮保留 | 按近期内容的 Token 成本反向选择，再保护工具调用和结果的配对 | 公开资料不足以确认使用本项目相同的轮次 ID、阈值或切点 |

### 8.1 DeepSeek Harness 的关键区别在切点

与项目里的[压缩机制笔记](deepseek-harness-context.md)对齐，以下按提交 [9e7a095](https://github.com/deepseek-ai/deepseek-harness/commit/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b) 阅读，插件和配置会改变实际行为。

1. 在 [compaction-basic/src/index.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L175-L241) 查找 `agent/pre-step`、`compactIfNeeded` 和 `context-overflow`。启用自动处理后，可以在请求前判断压力，也可以在服务端报告溢出后进入恢复流程。
2. [基础策略说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#L59-L88) 区分了“何时开始压缩”和“保留多少近期原文”。第 2～5 节的练习只使用一个消息预算。[项目配置](#budget-flow)分别用 `threshold_ratio` 和 `retain_ratio` 控制这两个量。
3. 对照 [region.ts 的范围选择](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts#L119-L140)。它从较新的内容开始累计 Token，到达保留目标后检查切点。如果切点破坏了工具调用配对，就把边界移到更早的位置。这和本章从近期向前尝试的思路相近，具体的分组单位和停止条件不同。
4. 配置了[工具结果修剪插件](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-tool-result-pruner/README.zh.md) 时，可以先保留超长文本的头尾并标明省略部分。压力降下来就能省去摘要请求。必要时再由[摘要器](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts)处理旧范围。

```mermaid
flowchart TD
    P["同一问题：工具返回后上下文过长"] --> A["本教程"]
    P --> B["DeepSeek Harness：基础策略示意"]
    P --> C["Claude Code：公开资料归纳"]
    A --> A1["固定系统消息与当前轮，移出早期整轮"]
    A1 --> A2["必要消息仍超预算就停止"]
    B --> B1["按配置修剪过大的工具输出，重新评估"]
    B1 --> B2["仍有压力时，保护工具配对，摘要较早范围"]
    C --> C1["旧版分析：按条件缩减工具内容等"]
    C1 --> C2["必要时自动摘要，具体路径受版本和开关影响"]
```

### 8.2 Claude Code 要区分旧版分析和现行文档

如果你说的是曾随 npm 包暴露的 **Claude Code v2.1.88**，可以读第三方研究 [Dive into Claude Code，第 4.3 节](https://arxiv.org/pdf/2604.14228#page=11) 和[第 7.3 节](https://arxiv.org/pdf/2604.14228#page=20)。这份研究分析的是特定客户端快照。作者描述了工具结果预算控制、旧内容清理、`microcompact`、上下文折叠以及按需调用模型生成摘要等路径。部分路径由构建或运行开关控制，不能把这些步骤当成每次请求都会依次执行的固定流程。版本与证据范围见[论文附录](https://arxiv.org/pdf/2604.14228#page=52)。

[Claude Code 官方文档中的 When context fills up](https://code.claude.com/docs/en/how-claude-code-works#when-context-fills-up) 说明，达到自动压缩条件时对话会被整理成摘要，早期细节仍可能遗漏。单个文件或工具结果反复撑满窗口时，自动压缩也可能停止并报错。这里能核实的是公开产品行为，旧快照无法证明现行客户端采用完全相同的内部代码。

## 9. 验收后再做什么？

先确认四件事。配置模式下达到阈值就选择窗口，最终请求恰好等于预算时可以发送。只移出早期整轮。当前轮的工具请求和结果始终配对。选择上下文的过程不会改写原始历史。

| 遇到的现象 | 本章处理 | 后续改进 |
| --- | --- | --- |
| 最新用户问题单独就超限 | 明确报告估值和预算 | 分段读取文件，或请用户缩小处理范围 |
| 工具单次返回过大 | 停止下一次模型请求 | 通过 [ToolResultPruner 相关接口](../src/agent_harness/context/pruner.py) 构建有标记的预览，保留按 `call_id` 取回原文的能力 |
| 早期约束退出窗口 | 原文仍在会话，模型本次看不到 | 用 [ContextCompressor](../src/agent_harness/context/summary/compressor.py) 提取目标、约束、已完成事项，整组复测后再加入 |
| 长会话多次重复分词 | 保留正确性优先的实现 | 先测耗时，再缓存稳定的工具定义估值，再优化 [SlidingWindow](../src/agent_harness/context/window.py) 的计量次数 |
| API 返回上下文溢出 | 区分本地估算和服务端限制 | 核对真实负载并有界缩减，避免无限重试或重新执行已产生副作用的工具 |
| `finish_reason="length"` | 先检查输出是否被截断 | 结合实际输入、生成上限和错误信息判断，不能仅凭这个值断定历史过长 |

若以后加入摘要或召回记忆，优先保留必要原文，再根据剩余预算决定是否加入参考资料。不要把工具输出提升为系统指令。可以用 `dataclasses.replace` 构造一份临时用户消息，保留原来的 `turn_id`，再对整组消息复测。模型摘要还需要独立预算和超时，避免压缩过程再次触发同一个压缩循环。
