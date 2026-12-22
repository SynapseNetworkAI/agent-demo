# 手写 ContextManager.build() · Token 预算检查与按 turn_id 滑动窗口

[看工具调用流程](#loop) · [手写实现](#build) · [跑数字示例](#demo) · [接回引擎](#wire) · [离线测试](#test) · [对照 DeepSeek Harness 和 Claude Code](#compare)

**每次调用模型前，从完整会话中选出一份预算内的消息列表。** 举例说，问“查磁盘”时全量历史只有 64 Token。工具执行后，同一次提问的下一次模型请求变成了 113 Token。假设可用于消息的预算为 100，这时要把最早的一整轮移出本次请求，保留当前工具请求与结果。第 5 节可以用本地 DeepSeek 词表重现这个过程。

这是一份手写教程。第一版只写预算检查和连续滑动窗口。先在第 4 节完成三个代码块，跑通第 5 节，再考虑将第 6 节接到启动入口。摘要、长期记忆、工具内容截断留到后续练习。已有 [SessionManager](python-session-manager.md#turn-id) 仍负责按完整轮次保存历史。

<a id="loop"></a>

## 1. build() 应该放在哪里？

[engine.run()](../src/agent_core/engine.py) 已经预留了分支。引擎进入循环前生成一次 `turn_id`，每次准备调用 `model.decide()` 时重新构建输入。两个可选参数都省略时，仍会发送完整快照。

```mermaid
sequenceDiagram
    participant E as engine.run
    participant S as Session
    participant C as ContextManager
    participant T as TokenMeter
    participant M as Model
    participant F as 本地工具
    E->>S: 追加 user，分配 t3
    loop 每次模型决策前
        E->>C: build(session, token_budget=100)
        C->>S: snapshot()
        S-->>C: 完整有序历史
        C->>T: count(完整历史或候选窗口)
        T-->>C: 估算消息 Token
        alt 系统指令和当前轮已经超预算
            C-->>E: 抛出 ContextBudgetError，本次不调用模型
        else 得到合规窗口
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
    end
```

| 对象 | 你要追踪的值 |
| --- | --- |
| [Session](../src/agent_core/session/session.py) | `session.snapshot()` 给出会话原文。已有的 `turn_messages(tid)` 适合查看某轮 |
| [TokenMeter](../src/agent_core/context/token_meter/token_meter.py) | `meter.count(history)` 计量 Message 元组，`meter.count_payload(tools)` 计量工具描述 |
| [ContextManager 接口](../src/agent_core/context/manager.py) | `build()` 选出一份可发送的 `tuple[Message, ...]`，不调用模型、不保存会话 |
| [模型适配器](../src/agent_core/models/deepseek.py) | `decide()` 发送选中的内容，拿到实际 `usage`，返回 `Call` 或 `Answer` |

**一轮提问可以包含多次模型请求。** `session_id` 在整个对话中不变，`turn_id` 在同一次提问中不变，`call_id` 把单次本地工具请求和结果配成一对。SQLite 的 `position` 用于恢复全局顺序，裁剪时不用为消息重新编号。

## 2. 先算消息预算，再和快照比较

```text
token_budget = 本地采用的总窗口上限
             - 预留输出
             - 安全余量
             - 本次请求的工具定义估值

允许发送的条件为 meter.count(request_history) <= token_budget
```

用 [application.toml](../config/application.toml) 中的 DeepSeek 配置做一次演算。下面的 8,192 和 2,048 是本地练习参数。部署时还要核实所用模型的实际上下文窗口、单独输入上限与输出上限。

| 项目 | Token | 获取方式 |
| --- | ---: | --- |
| 本地总窗口 | 8,192 | 教学上限，方便用小历史触发裁剪 |
| 预留输出 | 1,024 | `settings.model.max_tokens` 是生成上限 |
| 安全余量 | 2,048 | 给消息模板、估值误差和服务端开销留空间 |
| 工具定义 | 63 | 本项目当前本地工具 schema 加内置搜索声明的本地估值 |
| **留给消息** | **5,057** | `8192 - 1024 - 2048 - 63` |

这几项容易算重。

- `system`、历史工具调用和返回值都在消息列表里，已经由 `count()` 计算。请求的 `tools` 字段另外只扣一次。
- [registry.schemas()](../src/agent_core/tools/registry.py) 提供可发送的工具描述。`registry.tools()` 是本地 Python 函数映射，只交给引擎执行。
- [to_chat_messages()](../src/agent_core/models/chat_messages.py) 会恢复助手的 `raw_message` 和工具结果的 `tool_call_id`。本地 `turn_id` 不会传给模型。仅对 `msg.text` 分词可能漏掉工具参数、角色和供应商扩展字段。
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

### 4.1 先区分两个同名类

| 文件 | 你要写的内容 |
| --- | --- |
| [context/manager.py](../src/agent_core/context/manager.py) | `ContextManager(Protocol)` 只描述接口。引擎用它做类型标注 |
| [context/contextManager/ContextManager.py](../src/agent_core/context/contextManager/ContextManager.py) | 具体类。按顺序写入第 4.2、4.3、4.4 节三个代码块，替换原来的占位实现 |
| [context/contextManager/__init__.py](../src/agent_core/context/contextManager/__init__.py) | 已导出具体类，沿用现有导入路径即可 |

如果你在协议里试写了 `budget = TokenMeter.count(history)`，先把协议恢复成下面这样。这里的 `...` 保留方法签名，实际逻辑写在具体类。不要在具体类里再导入同名协议覆盖它。

<!-- protocol -->
```python
from typing import Protocol

from ..contracts import Message
from ..session import Session


class ContextManager(Protocol):
    """约定引擎需要的方法，具体算法由实现类提供。"""

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> tuple[Message, ...]:
        """在消息预算内构造本次模型输入，保持原始会话不变。"""
        ...
```

`TokenMeter` 也是协议。`count(self, messages)` 是实例方法。直接写 `TokenMeter.count(history)` 会把 `history` 传给 `self`，缺少 `messages` 参数。在具体类的构造方法里保存 `self.meter = meter` 后，调用 `self.meter.count(history)` 即可。建议把算出的用量叫 `total`，把可用上限叫 `token_budget`。

### 4.2 第一个代码块 · 计算预算并找出轮次起点

写入具体实现文件的开头。用一次遍历记录起点，避免为每个 ID 都调用 `session.turn_messages()` 反复扫描整个列表。

<!-- helpers -->

```python
import json

from agent_core.context.token_meter import TokenMeter
from agent_core.contracts import Message
from agent_core.session import Session
from agent_core.session.store import validate_turn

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

紧接着写在同一个文件里。这里只读消息。过去的轮次可以调用 [validate_turn()](../src/agent_core/session/store.py)，它要求末尾已经有最终回答。**当前轮不能直接套用这个校验。** 第一次请求时它可能只有一个 `user`，第二次请求时可能以 `tool` 结束。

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

当前 [DeepSeekModel](../src/agent_core/models/deepseek.py) 每步最多返回一次本地调用，工具也串行执行，所以可以按两条一组校验。切换到并行工具之前，需要同步修改引擎、存储和这里的配对规则。模型的服务端搜索记录可以留在助手原始响应中，无需人为添加本地工具消息。

### 4.4 第三个代码块 · 实现 build()

<!-- build -->
```python
class ContextManager:
    """先保证当前问题和工具记录完整，再保留连续的近期历史。"""

    def __init__(self, meter: TokenMeter) -> None:
        # 传入已经初始化好的计量器。每次 build 复用同一个分词器。
        self.meter = meter

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> History:
        # 1. 参数检查。第一版只支持原始会话，避免静默丢掉调用者传入的记忆。
        if type(token_budget) is not int or token_budget <= 0:
            raise ContextBudgetError("消息预算必须是正整数")
        if memories:
            raise NotImplementedError("第一版尚未接入记忆，请使用默认空元组")

        # 2. 只读一次快照。先检查结构，即使全量放得下，也不能发送孤立的工具结果。
        history = session.snapshot()
        starts = turn_starts(history)
        check_request(history, starts)

        # 3. 快速路径。恰好等于预算也允许通过。
        total = self.meter.count(history)
        if total <= token_budget:
            return history

        # 4. 固定开头的系统指令和最后一个 turn_id 的全部消息。
        system = history[:starts[0]]
        current = history[starts[-1]:]
        selected = system + current
        required = self.meter.count(selected)
        if required > token_budget:
            raise ContextBudgetError(
                f"系统消息和当前轮约需 {required} Token，消息预算只有 {token_budget}"
            )

        # 5. 从最近的旧轮次向前尝试。最早起点对应全量，步骤 3 已确认超限。
        # 最后一个起点对应当前轮，步骤 4 已保留，所以只遍历中间的起点。
        for start in reversed(starts[1:-1]):
            candidate = system + history[start:]
            if self.meter.count(candidate) > token_budget:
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

这一节只依赖第 4 节。把下面的代码保存为项目根目录下的 `try_context.py`，在 `agent-core` 目录运行 `uv run python try_context.py`。示例使用临时内存会话，不连接模型，不执行真实工具，也不写入现有数据库。

<!-- demo -->

```python
from agent_core.context.contextManager import ContextManager
from agent_core.context.contextManager.ContextManager import ContextBudgetError
from agent_core.context.token_meter.DeepSeekTokenMeter import DeepSeekTokenMeter
from agent_core.contracts import Message
from agent_core.session import SessionManager

meter = DeepSeekTokenMeter()  # 读取 model.deepseek.tokenizer_path
manager = ContextManager(meter)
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
        chosen = manager.build(session, token_budget=budget)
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

前三行的数字依次为“本次消息预算、完整历史估值、选中窗口估值”。使用当前项目的 [DeepSeekTokenMeter](../src/agent_core/context/token_meter/DeepSeekTokenMeter.py) 和本地词表，输出如下。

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

在 [engine.py](../src/agent_core/engine.py) 的循环中找到下面的分支，原样保留即可。即使同一个 `turn_id` 有多次工具调用，工具执行后的 `continue` 也会回到这个分支。把 `build()` 移到循环前，就会漏算后续工具结果。

```python
if context_manager is not None and token_budget is not None:
    request_history = context_manager.build(history, token_budget=token_budget)
    check_timeout()
else:
    request_history = history.snapshot()

decision = model.decide(request_history)
```

`run()` 要求 `context_manager` 和 `token_budget` 一起传入。只完成第 4 节时，显式传这两个参数就能使用窗口。运行命令行时，还需要完成下面的装配。`run_from_config()` 当前只传入 `session`、步数和超时，默认仍发全量快照。

### 6.2 工具定义只维护一份

在 [DeepSeekModel](../src/agent_core/models/deepseek.py) 的 `__init__` 和 `decide` 之间加一个方法。保留类内缩进。

<!-- tools -->
```python
    def request_tools(self) -> list[dict[str, object]]:
        """计量和发送共用一个工具列表构造方法，包含已启用的服务端搜索。"""
        tools = [dict(schema) for schema in self.registry.schemas()]
        if self.config.web_search:
            tools.insert(0, {"type": "deepseek_web_search"})
        return tools
```

然后在 `decide()` 里把从 `tools = list(self.registry.schemas())` 到插入搜索工具的三行替换为下面这一行。保留后面的计量、发送和响应解析。

```python
        tools = self.request_tools()
```

这样计算预算和实际发送时都遵循同一套工具构造规则。下面假设同一次 `run` 的工具列表固定，所以定义开销可以提前算一次。如果以后每次模型决策都会动态路由工具，需要把这部分预算也放回循环，按实际准备发送的列表更新。

### 6.3 让启动入口创建管理器

在 [run_from_config()](../src/agent_core/engine.py) 保留 `model = create_model(registry, settings.model)` 以及之前的代码。从这行之后到本函数末尾，改成下面这段。这里把具体类起别名 `WindowManager`，避免和文件顶部的同名协议混淆。

<!-- wire -->
```python
    # 放在 run_from_config 内，紧接 model = create_model(registry, settings.model)。
    from agent_core.context.contextManager import ContextManager as WindowManager
    from agent_core.context.contextManager.ContextManager import message_budget
    from agent_core.models.deepseek import DeepSeekModel

    manager = None
    budget = None
    if isinstance(model, DeepSeekModel) and model.meter is not None:
        # 这两个数字是本地练习策略。模型和工具集合在本次 run 中固定。
        meter = model.meter
        manager = WindowManager(meter)
        budget = message_budget(
            window=8192,
            output=settings.model.max_tokens,
            safety=2048,
            tools=meter.count_payload(model.request_tools()),
        )

    sessions = SessionManager(settings.session)
    with sessions.open(session_id) as session:
        return run(
            prompt, model, registry.tools(),
            max_steps=steps,
            timeout=settings.agent.timeout,
            session=session,
            context_manager=manager,
            token_budget=budget,
        )
```

这段代码沿用现有的模型工厂和配置，复用模型已经加载的 `meter`。当前只为配置了本地词表的 DeepSeek 实例接入窗口。其他适配器或没有计量器时，两个参数同时为 `None`，继续走原来的全量路径，**没有预算保护**。若应用要求请求必须受预算限制，应在无法获取计量器时明确抛错。练习中的两个常量没有对应的 TOML 配置项，后续再把它们连同配置校验移入配置层。

### 6.4 如何确认真的裁剪了？

在 `model.decide(request_history)` 前设置断点，对比 `history.message_count`、`len(request_history)` 和 `[m.turn_id for m in request_history]`。再进入 `DeepSeekModel.decide()`，查看 `messages`、`message_tokens`、`tool_tokens` 和响应的 `usage.prompt_tokens`。供应商的统计口径和本地估算可能不同。

如果每次仍发完整历史，先检查 `context_manager` 与 `token_budget` 是否都传入，再确认 `total` 是否已经超过预算。已经在适配器中打印 Token，并不意味着引擎已经启用了窗口。

<a id="test"></a>

## 7. 离线单元测试和真实词表回放

将下面的代码保存到 `tests/test_context_manager.py`。第 4 节写完就可以先运行，测试直接向 `run()` 传入管理器。前 6 个测试使用可预测的假计量器，便于精确制造边界。最后一个测试使用 [deepseek_disk.json](../tests/fixtures/deepseek_disk.json)、本地 DeepSeek 分词器和模拟 SDK，检查最终传给 SDK 的两次请求。

<!-- tests -->
```python
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openai.types.chat import ChatCompletion

from agent_core.config import DEFAULT_CONFIG, ModelConfig
from agent_core.context.contextManager import ContextManager
from agent_core.context.contextManager.ContextManager import (
    ContextBudgetError, message_budget, turn_starts,
)
from agent_core.contracts import Answer, Call, Message
from agent_core.engine import run
from agent_core.models.deepseek import DeepSeekModel
from agent_core.session import SessionManager
from agent_core.tools.bootstrap import create_default_registry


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
        self.manager = ContextManager(self.meter)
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
            self.manager.build(session_of(*self.history), token_budget=0)
        session = session_of(*self.history)
        self.assertEqual(turn_starts(self.history), [2, 4, 8])
        total = sum(len(m.text) for m in self.history)
        self.assertEqual(self.manager.build(session, token_budget=total), self.history)
        self.meter.count.assert_called_once_with(self.history)

    def test_whole_turn_or_nothing(self):
        session = session_of(*self.history)
        keep_b = self.system + self.b + self.now
        limit = self.meter.count(keep_b)
        self.assertEqual(self.manager.build(session, token_budget=limit), keep_b)
        # 少 1 个单位就必须移出整个 b，即使更早、更短的 a 还能放下。
        self.assertEqual(self.manager.build(session, token_budget=limit - 1),
                         self.system + self.now)
        self.assertEqual(session.snapshot(), self.history)

    def test_current_turn_survives_multiple_tools(self):
        current = self.now + pair("c", "2") + pair("c", "3")
        session = session_of(*self.a, *current)
        limit = self.meter.count(current)
        self.assertEqual(self.manager.build(session, token_budget=limit), current)
        with self.assertRaises(ContextBudgetError):
            self.manager.build(session, token_budget=limit - 1)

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
                self.manager.build(session_of(*items), token_budget=10000)

    def test_required_too_large_stops_before_model(self):
        model = Mock()
        with self.assertRaises(ContextBudgetError):
            run("用户问题已经太长", model, {}, context_manager=self.manager, token_budget=1)
        model.decide.assert_not_called()

    def test_huge_tool_result_stops_second_request(self):
        model = Mock()
        model.decide.side_effect = [Call("c1", "disk", "{}"), Answer("不应到达")]
        tool = Mock(return_value="x" * 200)
        session = session_of()
        with patch("builtins.print"), self.assertRaises(ContextBudgetError):
            run("查磁盘", model, {"disk": tool}, session=session,
                context_manager=self.manager, token_budget=100)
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
        rows = json.loads((Path(__file__).parent / "fixtures" / "deepseek_disk.json")
                          .read_text(encoding="utf-8"))
        self.enterContext(patch.dict(os.environ, {"OFFLINE_TEST_KEY": "offline"}))
        self.enterContext(patch("builtins.print"))
        sdk = self.enterContext(patch("agent_core.models.deepseek.OpenAI"))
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
            context_manager=ContextManager(meter), token_budget=budget)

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

在 `agent-core` 下分别执行这两条命令。第一条单独跑本章测试，第二条检查整个项目。

```sh
uv run python -m unittest discover -s tests -p 'test_context_manager.py' -v
uv run python -m unittest discover -s tests -v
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
2. [基础策略说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#L59-L88) 区分了“何时开始压缩”和“保留多少近期原文”。本章只使用一个消息预算。不要直接把其他项目的默认阈值当成你的模型容量。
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

先确认四件事。预算刚好相等时能通过，超限时只移出早期整轮，当前问题和工具结果始终配对，失败和成功都不会改写原始历史。

| 遇到的现象 | 本章处理 | 后续改进 |
| --- | --- | --- |
| 最新用户问题单独就超限 | 明确报告估值和预算 | 分段读取文件，或请用户缩小处理范围 |
| 工具单次返回过大 | 停止下一次模型请求 | 通过 [ToolResultPruner 相关接口](../src/agent_core/context/pruner.py) 构建有标记的预览，保留按 `call_id` 取回原文的能力 |
| 早期约束退出窗口 | 原文仍在会话，模型本次看不到 | 用 [ContextCompressor](../src/agent_core/context/compressor.py) 提取目标、约束、已完成事项，整组复测后再加入 |
| 长会话多次重复分词 | 保留正确性优先的实现 | 先测耗时，再缓存稳定的工具定义估值，或引入 [SlidingWindow](../src/agent_core/context/window.py) 分离窗口策略 |
| API 返回上下文溢出 | 区分本地估算和服务端限制 | 核对真实负载并有界缩减，避免无限重试或重新执行已产生副作用的工具 |
| `finish_reason="length"` | 先检查输出是否被截断 | 结合实际输入、生成上限和错误信息判断，不能仅凭这个值断定历史过长 |

若以后加入摘要或召回记忆，优先保留必要原文，再根据剩余预算决定是否加入参考资料。不要把工具输出提升为系统指令。可以用 `dataclasses.replace` 构造一份临时用户消息，保留原来的 `turn_id`，再对整组消息复测。模型摘要还需要独立预算和超时，避免压缩过程再次触发同一个压缩循环。
