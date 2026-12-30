# 手写 TokenMeter · 每次请求用了多少 Token？

[项目首页](../README.md) · [复习 Agent 循环](agent-loop.md) · [上下文管理与压缩](deepseek-harness-context.md) · [手写实现](#practice) · [离线测试](#tests) · [Harness 校准公式](#calibration)

你问了一次“磁盘还剩多少”，引擎调用了两次模型。**想知道每次请求实际用了多少，先看每个响应的 `usage`。想在发送前判断历史是否过长，再写 `TokenMeter` 做估算。** 两个数可以对照，但分别解决不同的问题。

这份教程沿用项目里的 [TokenMeter 协议](../src/agent_harness/context/token_meter/base.py)、[Message](../src/agent_harness/contracts.py) 和 [DeepSeekModel](../src/agent_harness/models/deepseek.py)。先写一个纯 Python 估算器，接到适配器，再用现有 mock 数据测试。第 6 节用一个纯函数复现 Harness 的校准公式。所有代码都在本文中，文件路径是你手写时的目标位置。

## 1. 先看两轮请求，用数据分清三个问题

在 `agent-harness` 目录运行以下命令。它只读 [磁盘查询回放](../tests/fixtures/deepseek_disk.json)，无需密钥，也不会查询你的硬盘。

```sh
../.venv/bin/python - <<'PY'
import json
from pathlib import Path

responses = json.loads(Path("tests/fixtures/deepseek_disk.json").read_text(encoding="utf-8"))
task_total = 0
for step, response in enumerate(responses, start=1):
    # usage 属于整个响应。即使 choices 有多项，也只记录一次。
    usage = response["usage"]
    task_total += usage["total_tokens"]
    print(step, response["choices"][0]["finish_reason"],
          usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"])
print("本次任务累计", task_total)
PY
```

| 请求 | 结束原因 | 输入 `prompt_tokens` | 其中缓存命中 / 未命中 | 输出 `completion_tokens` | 其中推理 | 本次 `total_tokens` |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 第 1 次 | `tool_calls` | 1,295 | 128 / 1,167 | 41 | 17 | 1,336 |
| 第 2 次 | `stop` | 1,379 | 256 / 1,123 | 93 | 4 | 1,472 |
| 两次合计 | — | 2,674 | 384 / 2,290 | 134 | 21 | **2,808** |

- **这次到底花了多少 Token？** 第 2 次输入 1,379，输出 93，所以总量是 1,472。第一次虽然只要求执行工具，生成工具名、参数等也会消耗输出。
- **这个任务累计用了多少？** 两个响应的总量相加，1,336 + 1,472 = 2,808。历史内容再次发出时会再次计入当次输入。缓存命中仍属于输入，费用要按相应计价规则另算。
- **下次请求还能放多少内容？** 估算下次准备发送的消息和工具定义，并预留输出空间。累计 2,808 无法回答这个问题。

第 2 次比第 1 次多了 84 个输入 Token。中间新增了助手的调用请求、本地工具结果及相应的消息格式。单凭这个差值，无法断定工具返回值本身占 84 个 Token。

```mermaid
sequenceDiagram
    participant E as engine.run
    participant D as DeepSeekModel
    participant M as TokenMeter
    participant API as DeepSeek API
    participant L as 本地工具
    E->>D: 第 1 次 decide，传入用户问题
    D->>M: 估算消息和本轮工具定义
    M-->>D: 输入估算值
    D->>API: 用户问题和工具定义
    API-->>D: tool_calls，输入 1295，输出 41
    D->>D: 记录本次 usage，合计 1336
    D-->>E: Call
    E->>L: 执行 get_disk_space
    L-->>E: 磁盘数据
    E->>E: 追加助手调用请求和工具结果
    E->>D: 第 2 次 decide，传入三条消息
    D->>M: 重新估算消息和本轮工具定义
    M-->>D: 新的输入估算值
    D->>API: 用户问题、助手调用、工具结果和工具定义
    API-->>D: stop，输入 1379，输出 93
    D->>D: 记录本次 usage，合计 1472
    D-->>E: Answer
    E->>E: 追加最终回答并结束
```

图里在适配器加入了本教程的观测步骤。[当前循环](../src/agent_harness/engine.py) 每次执行 `model.decide(history.snapshot())`。第一次返回的 `Call` 是第一次的输出，回传给模型时又成为第二次输入的一部分。执行本地函数本身没有向模型发请求。

### 读 DeepSeek Chat Completions 的 usage

按 [DeepSeek 对话补全响应字段](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 理解下面的关系。等式中涉及的可选明细以服务端实际返回为准。

```text
输入 = prompt_tokens
     = prompt_cache_hit_tokens + prompt_cache_miss_tokens    （两项都存在时）

输出 = completion_tokens                                    （已包含推理部分）
本次总量 = total_tokens = prompt_tokens + completion_tokens
任务累计 = 每个已观测到的独立请求的总量之和
```

第一轮里，`prompt_tokens_details.cached_tokens` 与 `prompt_cache_hit_tokens` 都是 128，只统计一次。`completion_tokens_details.reasoning_tokens` 的 17 已包含在 41 内。`max_tokens=1024` 是输出上限，实际输出看 `completion_tokens`。`finish_reason` 决定接下来怎么处理响应，不能用来推断用量。

用量缺失时记录“未知”。没有收到响应、SDK 内部重试、流式中断都可能让客户端缺少完整数据。本文统计应用能看到的响应，计费核对还需要供应商账单。

## 2. DeepSeek Harness 在请求之前怎么估算？

下面定位到 [deepseek-ai/deepseek-harness 的提交 9e7a095](https://github.com/deepseek-ai/deepseek-harness/commit/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b)，与本项目的[上下文笔记](deepseek-harness-context.md)使用相同版本。

### 2.1 为什么需要估算

模型把文本切成词元（Token），常见词、标点、数字、中文和代码的切分都可能不同。同样长的两个字符串可能占用不同数量的 Token。分词器可以对已知文本按相应模型的词表编码，但要还原整次请求，还需要知道消息模板、工具格式和服务端追加的内容。

[DeepSeek 的 Token 用量说明](https://api-docs.deepseek.com/zh-cn/quick_start/token_usage/) 提供了粗估参考和离线分词器。Harness 这一版选择了便于反复计算的固定比例算法，`measure()` 在本地运行，不额外请求模型。源码也提醒，中文及 JSON Schema 容易被低估。见 [Token Meter 说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/README.zh.md) 和 [projection.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/projection.ts#L51-L66)。

### 2.2 手算一条消息

[estimate.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/estimate.ts#L12-L104) 定义了三个数。每 4 个 JavaScript 字符串长度单位粗估 1 个 Token，每个内容块加 4，每条普通消息的角色再加 4。令 `D(s) = ceil(UTF16长度(s) / 4)`，`ceil` 表示向上取整。

| 对象 | 这一版 Harness 的估算规则 |
| --- | --- |
| 普通消息 | 角色开销 4，加上所有内容块各自的估值 |
| 文本块、推理块 | `D(文本) + 4`，每个块单独算 |
| 工具调用块 | `D(工具名) + D(原始参数字符串) + 4`，名称与参数分别取整 |
| 系统消息 | 文本块去掉首尾空白，忽略空块，用两个换行拼接。结果空则 0，否则 `D(拼接结果) + 4`，不再加块开销 |
| 工具定义列表 | 空列表为 0，否则 `D(紧凑 JSON 数组) + 4`，整个列表只加一次开销 |
| 其他结构块 | 通常用 `D(块的 JSON) + 4`。图片、文件还涉及[模型路由的处理](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/route-pricing.ts) |

例如“磁盘还剩多少”有 6 个 UTF-16 单元，单独一条用户消息估算为 `4 + 4 + ceil(6 / 4) = 10`。调用 `get_disk_space` 时，名称长度 14，参数 `{}` 长度 2，调用块估算为 `4 + ceil(14 / 4) + ceil(2 / 4) = 9`。这 9 还没加助手角色和可能存在的推理块。

**为什么 10 和响应中的 1,295 差这么多？** 10 只估算了这个问题。实际请求还声明了工具，且本地算法没有完整的服务端输入模板。回放文件也把部分内容替换成占位文本。仅凭回放无法将差额精确分摊到每个字段。

### 2.3 估算、累计和校准分开做

| 要解决的问题 | Harness 里的入口 | 数据来自哪里 |
| --- | --- | --- |
| 各类内容分别多大 | [contextBreakdown](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/breakdown-projection.ts) | 当前可见的系统消息、普通消息、工具定义的本地估值 |
| 已经累计用了多少 | [tokenUsage](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/usage-projection.ts#L105-L144) | 服务端用量事件。同一次尝试的新累计样本替换旧样本，重试开启新尝试 |
| 状态栏显示多少 | [contextPressure](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/usage-projection.ts#L146-L213) | 最近一次上报的输入量，加上之后可见内容的估算变化 |
| 下一次请求是否需要压缩 | [measure()](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/index.ts#L150-L196) 与 [compaction-basic](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L352-L395) | 计量器提供校准后的估值，压缩模块结合窗口和输出预留判断 |

Harness 的 [DeepSeek Messages 适配器](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/translate.ts#L35-L43) 把 `input_tokens`、`cache_read_input_tokens`、`cache_creation_input_tokens`、`output_tokens` 分别记录为未缓存输入、缓存读取、缓存写入和输出，四项互不重叠。[汇总函数](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/index.ts#L55-L70) 将四项相加。你的项目用的是 Chat Completions，`prompt_tokens` 已经覆盖缓存部分，直接取 `total_tokens` 即可。将 Harness 的相加公式照搬到这里会重复统计缓存。

<a id="practice"></a>

## 3. 第一步，手写消息估算器

先保留 [context/token_meter/base.py](../src/agent_harness/context/token_meter/base.py) 中的 `TokenMeter(Protocol)`。它约定 `count`、`count_payload` 和 `text_tokens`。我们在同目录新建 `heuristic.py` 写具体逻辑。Python 允许实现类不继承协议，只要它提供签名匹配的 `count`，就能用在要求 `TokenMeter` 的位置。

按下面三段顺序写进 **`src/agent_harness/context/heuristic.py`**。这一文件只依赖 Python 标准库和项目已有的 `Message`。

### 3.1 先算字符串和工具定义

```python
import json
from collections.abc import Mapping, Sequence

from agent_harness.contracts import Message

# 这三个值取自上面的 Harness 版本，是估算参数。
CHARS_PER_TOKEN = 4
BLOCK_OVERHEAD = 4
ROLE_OVERHEAD = 4


def text_tokens(text: str) -> int:
    """模拟 JavaScript 字符串的 length，再向上取整。"""
    # UTF-16-LE 不带字节序标记，每个编码单元占两个字节。
    # 例如 Python 的 len("😀") 为 1，而 JS 的 "😀".length 为 2。
    units = len(text.encode("utf-16-le")) // 2

    # 整数除法向下取整。先加 3 再除以 4，就能把 1~4 算成 1，5~8 算成 2。
    return (units + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def compact_json(value: object) -> str:
    """保留中文字符，去掉排版用的空格，近似 JSON.stringify。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def count_tools(tools: Sequence[Mapping[str, object]]) -> int:
    """只接收这一轮要发给模型的工具定义。"""
    if not tools:
        return 0
    return text_tokens(compact_json(tools)) + BLOCK_OVERHEAD
```

`registry.tools()` 返回供引擎执行的 Python 函数，`registry.schemas()` 返回模型可见的工具定义。计量时使用适配器最终准备发送的列表，包含按配置插入的 `deepseek_web_search`。若将来有工具路由，只计量本次选中的定义。工具返回的磁盘数据属于下一轮的 `tool` 消息，另算一次。

### 3.2 处理最容易重复统计的 assistant 消息

查看 [engine.py](../src/agent_harness/engine.py) 处理 `Call` 的部分。它同时保存了 `text=decision.arguments_json` 和 `raw_message=decision.raw_message`。第二轮 [DeepSeekModel.decide](../src/agent_harness/models/deepseek.py) 恢复的是完整的 `raw_message`。如果把这两个字段相加，就会重复计算参数。

```python
def assistant_tokens(raw_message: str) -> int:
    """按 DeepSeek Chat Completions 的助手消息结构估算。"""
    raw = json.loads(raw_message)
    total = ROLE_OVERHEAD  # 同一条消息可以有多个块，角色只加一次。

    for key in ("content", "reasoning_content"):
        text = raw.get(key)
        # 有的工具请求 content 是空字符串，只计算真正有内容的块。
        if isinstance(text, str) and text:
            total += text_tokens(text) + BLOCK_OVERHEAD

    # 即使引擎目前只执行单个调用，计量时也要遍历实际出现的调用。
    for call in raw.get("tool_calls") or []:
        if call.get("type") == "function":
            function = call["function"]
            # arguments 已经是 JSON 字符串。再次 dumps 会引入多余的转义。
            total += text_tokens(function["name"])
            total += text_tokens(function["arguments"])
            total += BLOCK_OVERHEAD
        else:
            # 未识别的调用按结构粗估，以免整块漏掉。
            total += text_tokens(compact_json(call)) + BLOCK_OVERHEAD

    # 本项目还可能回传服务端搜索记录。这里只估算可见的记录，
    # 无法还原服务端在一次调用中实际读过的所有网页。
    for group in raw.get("server_tool_calls") or []:
        total += text_tokens(compact_json(group)) + BLOCK_OVERHEAD

    return total
```

对于本项目的文本消息，`content` 是字符串或空值。这里把可见的 `reasoning_content` 作为推理块估算，只返回长度，不打印内容。它与响应的 `reasoning_tokens` 含义不同，前者用于估算回传，后者描述上次生成。服务端如何处理回传字段仍以实际 `usage` 为准。

### 3.3 把单条消息组合成 TokenMeter

```python
class HeuristicTokenMeter:
    """估算一份将交给模型的消息快照。相同输入总是得到相同结果。"""

    def count_message(self, message: Message) -> int:
        if message.role == "system":
            # 项目每条系统消息只有一个文本块。
            text = message.text.strip()
            return text_tokens(text) + ROLE_OVERHEAD if text else 0

        if message.role == "assistant":
            if message.raw_message:
                # 直接返回，避免继续把 message.text 加第二遍。
                return assistant_tokens(message.raw_message)
            if message.call_id:
                # 和当前 DeepSeek 适配器的约束保持一致。
                raise ValueError("缺少原始工具调用消息")

        # 用户问题、纯文本回答和本地工具结果都按一个文本块估算。
        return ROLE_OVERHEAD + BLOCK_OVERHEAD + text_tokens(message.text)

    def count(self, messages: tuple[Message, ...]) -> int:
        # 每轮根据传入快照重新计算。不要把上一轮的 count 累加到实例上。
        return sum(self.count_message(message) for message in messages)
```

这是针对当前数据结构的教学实现。它保留了 Harness 的取整方法和主要结构开销，同时把 `role="tool"` 当成一个文本块，并为 DeepSeek 的 `server_tool_calls` 做了近似处理。它没有单独估算调用 ID、未识别的供应商扩展、图片和文件，也没有模拟完整的请求模板。以后接入其他模型时可以换实现，调用方继续依赖 `TokenMeter.count`。

写完可以先在 `agent-harness` 目录做一次小实验。

```sh
../.venv/bin/python - <<'PY'
from agent_harness.context.heuristic import HeuristicTokenMeter, count_tools
from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import Message
from agent_harness.tools.bootstrap import create_default_registry

# 变量标注的是协议，真正执行的是具体类的方法。
meter: TokenMeter = HeuristicTokenMeter()
messages = (Message("user", "磁盘还剩多少"),)
tools = [{"type": "deepseek_web_search"}, *create_default_registry().schemas()]
m = meter.count(messages)
t = count_tools(tools)
print("消息估算", m, "工具估算", t, "合计估算", m + t)
PY
```

按当前 [工具注册表](../src/agent_harness/tools/bootstrap.py)，输出为 `消息估算 10 工具估算 60 合计估算 70`。修改工具描述后，60 也可能改变。试着去掉联网搜索定义再运行，可以直接观察工具列表对本地估值的影响。

## 4. 第二步，记录每个响应的真实用量

最短的观察方法是在 `response = self.client.chat.completions.create(...)` 返回后设置断点，查看 `response.usage.prompt_tokens`、`response.usage.completion_tokens` 和 `response.usage.total_tokens`。先确认 `response.usage` 有值。项目使用 `stream=False`，每次调用正常返回一个完整响应。

为了方便离线测试，把字段读取写成一个独立函数。在 **`src/agent_harness/models/deepseek_usage.py`** 写入下面的代码。

```python
from dataclasses import dataclass

from openai.types.completion_usage import CompletionUsage


@dataclass(frozen=True)
class RequestUsage:
    """一个响应对应一条记录。None 表示供应商未给出该明细。"""

    prompt: int
    completion: int
    total: int
    cache_hit: int | None
    cache_miss: int | None
    reasoning: int | None


def read_usage(usage: CompletionUsage | None) -> RequestUsage | None:
    # 这个函数只读当前 SDK 的用量对象。没有 usage 或测试替身未提供有效对象时，
    # 继续处理模型回答，避免把未知用量当成数字参加计算。
    if not isinstance(usage, CompletionUsage):
        return None

    # SDK 的标准字段可以直接读取。DeepSeek 扩展字段从字典读取，
    # 避免编辑器提示 CompletionUsage 没有 prompt_cache_hit_tokens 属性。
    data = usage.model_dump()
    prompt_details = data.get("prompt_tokens_details") or {}
    completion_details = data.get("completion_tokens_details") or {}

    hit = data.get("prompt_cache_hit_tokens")
    if hit is None:
        # 只有缺失时才回退到标准字段。0 是有效的缓存命中数。
        hit = prompt_details.get("cached_tokens")

    return RequestUsage(
        prompt=usage.prompt_tokens,
        completion=usage.completion_tokens,
        total=usage.total_tokens,
        cache_hit=hit,
        cache_miss=data.get("prompt_cache_miss_tokens"),
        reasoning=completion_details.get("reasoning_tokens"),
    )
```

### 4.1 接到 DeepSeekModel._request

只需在 [models/deepseek.py](../src/agent_harness/models/deepseek.py) 找到两处打印。先在文件顶部增加导入。

```python
from agent_harness.context.heuristic import HeuristicTokenMeter, count_tools
from agent_harness.models.deepseek_usage import read_usage
```

对话和摘要共用 `_request()`。在 `tools = [] if text_only else self.request_tools()` 之后做下面的对照实验，与 `response = ...` 同一级缩进。练习中会额外计量一次工具，正式入口已在初始化阶段完成这项工作。可以用 `text_only` 区分两种请求，摘要请求的工具列表为空。练习估算器用于比较误差，实际摘要预算仍由 `ContextCompressor` 检查。

```python
        # history 是这一轮实际要发送的消息快照。工具列表也已经组装完成。
        message_estimate = HeuristicTokenMeter().count(history)
        tool_estimate = count_tools(tools)
        estimate = message_estimate + tool_estimate
        print(f"请求前 消息估算={message_estimate} 工具估算={tool_estimate} "
              f"输入估算={estimate} 输出预留={max_tokens}")
```

保留原有的 `create(...)` 调用，在 `if not response.choices` 之前插入下面的代码。可以去掉原有的实际输入数量打印，避免重复。

```python
        # 先记用量，再按 finish_reason 返回 Call、Answer 或处理异常。
        # 日志只输出数字和请求标识，不打印用户历史及推理正文。
        usage = read_usage(response.usage)
        if usage is None:
            print(f"请求后 id={response.id} 用量未知")
        else:
            print(f"请求后 id={response.id} 输入={usage.prompt} "
                  f"输出={usage.completion} 总量={usage.total} "
                  f"缓存命中={usage.cache_hit} 缓存未命中={usage.cache_miss} "
                  f"推理={usage.reasoning} 输入差值={usage.prompt - estimate:+d}")
```

用实际输入减去预估输入。结果为正说明低估，为负说明高估。不要拿包含输出的 `usage.total` 与输入估算作比较。这个位置可以同时观察 `tool_calls`、`stop` 和 `length` 的用量，`engine.run` 和 `Call | Answer` 都无需改动。

### 4.2 一次任务需要一份独立的统计

第 1 节的 `task_total` 属于当前任务。如果需要在 `run` 返回时拿到累计用量，可以在每次任务开始时建一个新的记录列表，由适配器通过回调追加每次的 `RequestUsage`，结束后求和。复用模型实例时，避免把多个任务的数混在一起。

遇到缺失值时建议同时显示“已知总量”和“未知请求数”。将来接入流式响应，应先判断上报的是累计快照还是增量。同一尝试先后收到累计 10 和 25，最终应记 25。Harness 也会在[同一次尝试中替换旧样本](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/usage-projection.ts#L117-L141)。

<a id="tests"></a>

## 5. 第三步，用 mock 数据验证

在 **`tests/context/token_meter/test_token_meter.py`** 手写以下测试。它们只依赖已有的 OpenAI SDK、标准库和仓库中的 JSON 文件。先验证能手算的边界，再检查两轮数据。

```python
import json
import unittest
from pathlib import Path

from openai.types.chat import ChatCompletion

from agent_harness.context.heuristic import HeuristicTokenMeter, count_tools, text_tokens
from agent_harness.contracts import Message
from agent_harness.models.deepseek_usage import read_usage

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "deepseek_disk.json"


class TokenMeterTests(unittest.TestCase):
    def setUp(self):
        self.meter = HeuristicTokenMeter()
        # 与 test_deepseek_loop.py 一样，恢复 SDK 类型及扩展字段，不访问网络。
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.first, self.second = [ChatCompletion.model_validate(row) for row in data]

    def test_rounding(self):
        self.assertEqual(text_tokens(""), 0)
        self.assertEqual(text_tokens("abcd"), 1)
        self.assertEqual(text_tokens("abcde"), 2)
        self.assertEqual(text_tokens("abc😀"), 2)  # 3 + 2 个 UTF-16 单元

    def test_messages_and_tools_are_separate(self):
        self.assertEqual(self.meter.count(()), 0)
        self.assertEqual(self.meter.count((Message("system", "   "),)), 0)
        self.assertEqual(self.meter.count((Message("system", " abc "),)), 5)
        self.assertEqual(self.meter.count((Message("user", "磁盘还剩多少"),)), 10)
        self.assertEqual(count_tools([]), 0)
        # 紧凑数组 [{},{}] 长度为 7，向上取整得 2，整个数组再加 4。
        self.assertEqual(count_tools([{}, {}]), 6)

    def test_call_and_tool_result(self):
        raw = self.first.choices[0].message
        call = raw.tool_calls[0]
        user = Message("user", "磁盘还剩多少")
        request = Message("assistant", call.function.arguments, call.id,
                          call.function.name, raw.model_dump_json(exclude_none=True))
        result = Message("tool", json.dumps({
            "total_gib": 1858.19, "used_gib": 707.08, "free_gib": 1151.11,
        }), call.id, call.function.name)

        # 助手角色 4 + 占位推理块 8 + 调用块 9 = 21。
        # 如果又算了 request.text，下面的断言就会失败。
        self.assertEqual(self.meter.count((request,)), 21)
        self.assertEqual(self.meter.count((result,)), 24)
        history = (user, request, result)
        self.assertEqual(self.meter.count(history), 55)
        self.assertEqual(self.meter.count(history), 55)  # 重复测量不累加

    def test_usage_per_request_and_task(self):
        first = read_usage(self.first.usage)
        second = read_usage(self.second.usage)
        assert first is not None and second is not None
        self.assertEqual((first.prompt, first.completion, first.total), (1295, 41, 1336))
        self.assertEqual((second.prompt, second.completion, second.total), (1379, 93, 1472))
        self.assertEqual((first.cache_hit, first.cache_miss, first.reasoning), (128, 1167, 17))
        self.assertEqual(first.total + second.total, 2808)
        self.assertEqual(second.prompt - first.prompt, 84)

    def test_missing_usage_and_zero_hit(self):
        self.assertIsNone(read_usage(None))
        # 明确的零不能被 cached_tokens 的旧数值覆盖。
        usage = self.first.usage.model_copy(update={"prompt_cache_hit_tokens": 0})
        record = read_usage(usage)
        assert record is not None
        self.assertEqual(record.cache_hit, 0)
```

从 `agent-harness` 运行。第一个命令验证刚写的 5 个测试，第二个复用[引擎现有的离线回放](../tests/models/test_deepseek_loop.py)，检查加上观测代码后工具循环仍然能正常工作。

```sh
../.venv/bin/python -m unittest tests.context.token_meter.test_token_meter -v
../.venv/bin/python -m unittest tests.models.test_deepseek_loop -v
```

如果想看到两轮打印，`test_deepseek_loop.py` 的 `setUp` 里有 `patch("builtins.print")`。直接用调试器在 `read_usage(response.usage)` 的下一行暂停两次即可，不需要改测试或真实调用 DeepSeek。

| 断点变量 | 第 1 次 | 第 2 次 |
| --- | ---: | ---: |
| `len(history)` | 1 | 3 |
| `message_estimate` | 10 | 55 |
| `tool_estimate` | 60 | 60 |
| `estimate` | 70 | 115 |
| `usage.prompt` | 1,295 | 1,379 |
| `usage.total` | 1,336 | 1,472 |

这张表只对应当前 mock 回放。表中的估算来自本地重新组装的请求，最后两行用量来自回放记录。两者足以练习计量流程，评测误差时还需要同一真实请求的完整输入和对应响应。

<a id="calibration"></a>

## 6. 进阶，Harness 如何用上次用量校准下一次估算？

### 6.1 为什么要记住上一次助手回答

假设两次请求使用相同的模型配置和工具列表。第一轮结束时，服务端告诉了我们这次输入和输出的总量。下一轮很大一部分历史仍旧相同，可以沿用这次观测，只估算后来发生的变化。

Harness 把最近一次成功的助手消息作为**锚点**，即用来比较的历史位置。可以在[记录锚点的代码](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/measurement-projection.ts#L45-L79)、[计算增减量的代码](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/surface-fold.ts#L102-L118)和 [measure 主逻辑](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/index.ts#L150-L196) 对照下面的流程。

```mermaid
flowchart TD
    A["读取当前可见的消息和本轮请求配置"] --> B["估算消息 S 与工具定义 T"]
    B --> C{"有锚点且请求头匹配吗？"}
    C -->|否| D["直接估算 T + S"]
    C -->|是| E["计算锚点处的消息估值 A，包含当时的助手输出"]
    E --> F{"有上次用量 U 且 U 至少为 T + A 吗？"}
    F -->|是| G["基准 B 取 U"]
    F -->|否| H["基准 B 取 T + A"]
    G --> I["计入变化量 S - A，结果至少为零"]
    H --> I
    D --> J["把估算值交给压缩模块"]
    I --> J
    J --> K{"达到压缩阈值吗？"}
    K -->|否| L["继续准备请求"]
    K -->|是| M["尝试修剪后重测，必要时摘要再重测"]
```

这里的请求头指 Harness 记录的规范化请求配置 `EpochHeader`，包含模型配置、工具等信息。它和 HTTP 鉴权头无关。源码使用 [headerEquals](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/index.ts#L63-L70) 检查，模型名相同不足以证明头相同。历史消息的新增或替换则通过下表中的差值反映。

| 符号 | 如何得到 | 统计范围 |
| --- | --- | --- |
| `S` | 现在的可见消息估值 | 含系统消息和已经回填的工具结果，排除工具定义 |
| `T` | 本轮工具定义估值 | 单独计算一次 |
| `A` | 上次请求时可见消息的估值 + 那次助手输出的估值 | 锚点刚好在助手回复之后，还没算之后的工具结果 |
| `U` | 锚点对应的那一次 API 上报的输入和输出总量 | 可缺失，使用单次值 |
| `B` | 取 `T + A` 与可用的 `U` 中较大者 | 防止偏小的样本把基准压到完整本地估值以下 |

当锚点和请求头匹配时，`measure().totalTokens = max(0, B + S - A)`。如果没有可用的上报值，代入 `B = T + A` 就得到 `T + S`。当替换较长的历史为短摘要时，`S - A` 可以是负数。上一轮的助手回答已经包含在基准内，不能再加一次。

### 6.2 用一个 Python 函数复现核心公式

以下是独立练习。可保存成临时文件 `meter_lab.py`，运行 `../.venv/bin/python meter_lab.py`。例子把锚点管理、请求头比较交给调用者，集中展示数学逻辑。

```python
def estimate_next(*, current: int, tools: int,
                  anchor: int | None, reported: int | None,
                  same_header: bool) -> int:
    # 首轮、换模型或工具列表变化时，按当前请求重新估算。
    if anchor is None or not same_header:
        return tools + current

    # 上轮结束时的消息已经包含当时的助手回答。
    baseline = tools + anchor
    if reported is not None:
        baseline = max(baseline, reported)

    # 工具结果会使差值变大，压缩旧消息可能使其变小。
    delta = current - anchor
    return max(0, baseline + delta)


# 用第 5 节手算的数字演示。T=60，A=10+21，S=10+21+24。
assert estimate_next(current=55, tools=60, anchor=31,
                     reported=1336, same_header=True) == 1360

# 工具定义变化时不复用原来的校准值。
assert estimate_next(current=55, tools=80, anchor=31,
                     reported=1336, same_header=False) == 135

# 没有 usage，或上报值小于本地完整估值时，都回退到本地估算。
for usage in (None, 50):
    assert estimate_next(current=55, tools=60, anchor=31,
                         reported=usage, same_header=True) == 115

# 假设锚点处有 1000，压缩后只剩 700，差值为 -300。
assert estimate_next(current=700, tools=200, anchor=1000,
                     reported=1336, same_header=True) == 1036
print("校准练习通过")
```

按练习数据，第一轮结束时 `A = 10 + 21 = 31`。第二轮多了估值为 24 的工具结果，`S = 55`。基准取 `max(60 + 31, 1336) = 1336`，所以预测为 `1336 + (55 - 31) = 1360`。第二次响应上报的输入为 1,379。这个例子展示了公式的工作方式，不能把 19 的差值当作真实环境下的误差保证。

### 6.3 为什么源码里还有一个 projectedTokens？

读 [usage-projection.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/usage-projection.ts#L146-L213) 时，注意采样时刻。

- **状态展示**用 `pressureTokens` 记录最近一次上报的输入量。此时记录的是助手消息加入之前的历史估值。`projectedTokens` 在这个输入量上加后续的历史变化，所以增量中包含助手回答。它主要供界面参考。
- **压缩判断**用 `measure().totalTokens`。它的锚点包含助手回答，上面演算时只再增加工具结果。两套公式选取的起点不同，不能把结果加在一起。

Harness 可以增量处理会话事件，替换历史时会扣除被替换部分的估值。完整的 `measure()` 仍然会遍历当前可见内容，见 [index.ts 的复杂度说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/src/index.ts#L138-L161)。第一版 Python 用 `sum` 每次重算，最便于检查正确性。

## 7. 下一步，用估值控制上下文预算

[ContextManager.open()](../src/agent_harness/context/manager.py) 在任务开始时计量一次固定工具定义。每次调用 `build(session)` 时，策略重新计量可见消息。模型返回 `Call` 之后，工具请求和结果都会进入当前轮，下一次消息估值随之变化。

```text
触发阈值 = min(10,000 × 0.8, 10,000 − 1,024) = 8,000
固定工具定义估值 = 63
首次对话输入 = 7,900 + 63 = 7,963
工具返回后输入 = 8,100 + 63 = 8,163
```

上面的数字与[增量摘要示例](context-compressor.md#summary-flow)一致。第 6 节的校准练习已经把工具定义算在总输入中，拿这种估值和阈值比较时无需再次相加。

```mermaid
flowchart TD
    A["ContextManager.open<br/>计算阈值与固定工具开销"] --> B["build(session)<br/>读取最新快照"]
    B --> C["计量可见消息<br/>加一次工具定义估值"]
    C --> D{"总输入达到阈值？"}
    D -->|否| F["model.decide"]
    D -->|是| G["滑动窗口选择整轮<br/>或使用手写摘要策略"]
    G --> H{"复测总输入 ≤ 阈值？"}
    H -->|是| F
    H -->|否| J["停止本次请求"]
    F -->|Call| K["追加工具请求和结果"]
    K --> B
    F -->|Answer| L["结束本轮"]
```

当前配置默认使用滑动窗口。若以后按决策动态选择工具，就需要按实际列表更新工具估值。完整的计算公式和边界测试见[预算与策略流程图](context-manager.md#budget-flow)。

**自测题**　如果下轮把 1,000 个 Token 的旧工具输出替换为 80 个 Token 的摘要，任务累计会减少吗？

累计不会减少，过去的请求已经发生。若其他内容与请求头保持不变，下一轮的本地估值会减少 920。如果摘要由另一次模型请求生成，那次请求的实际用量也应单独计入任务统计。
