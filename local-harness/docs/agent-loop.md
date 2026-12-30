# Agent 循环复习笔记｜每次请求到底发什么？

[进阶阅读｜DeepSeek Harness 如何管理和压缩上下文](deepseek-harness-context.md)

> **本地逐条追加，发请求时带上本轮需要的完整上下文。** 在本项目的 DeepSeek Chat Completions 调用方式下，仅发送最新的工具结果，模型就看不到原问题和之前的调用请求。

## 30 秒回顾

1. 用户提问一次，引擎把问题存进 `history`。
2. 模型每轮做一次决策。收到 `Answer` 就返回正文，收到 `Call` 就准备执行工具。
3. 引擎先记录模型的调用请求，再执行本地函数，最后记录工具结果。两条消息共用一个调用 ID。
4. 引擎把更新后的历史交给模型。循环持续到模型给出答案、预算耗尽或遇到无法恢复的错误。

**数轮次时，数模型请求。** 本地函数执行不算一次模型请求。以下示例沿用项目的简化约定，每轮最多一个工具调用，不含系统消息或历史裁剪。

## 用 2 + 3 跟踪一次完整调用

[你保存的实际响应](../src/agent_harness/models/docs/deepseek.md)里，`finish_reason` 为 `stop`，`tool_calls` 为 `null`。模型直接给出了 5，这条路径只需一次请求。下面假设第一轮指定调用 add，看看另一条路径。

| 编号 | 谁产生 | 写入历史的内容 |
| --- | --- | --- |
| ① | user | 2 + 3 等于多少？ |
| ② | assistant | 请求调用 add，参数为 `{"a":2,"b":3}`，ID 为 c1 |
| ③ | tool | 本地加法函数返回字符串 `"5"`，关联 c1 |
| ④ | assistant | 2 + 3 等于 5。 |

```text
第一次请求  [①]          → 模型返回 ②
本地执行    add(2, 3)    → 工具返回 ③
第二次请求  [①, ②, ③]   → 模型返回 ④，结束
```

**③ 是本地函数的返回值，第二次请求才把它送给模型。** ④ 可以直接返回给用户。若要继续多轮对话，还应保存④。

### 第二次请求里的 messages 长什么样？

下面只展示请求体中的 messages。ID 为示例值，实际调用时应原样使用模型返回的 ID。

```json
[
  {"role": "user", "content": "2 + 3 等于多少？"},
  {
    "role": "assistant",
    "content": null,
    "tool_calls": [
      {
        "id": "c1",
        "type": "function",
        "function": {"name": "add", "arguments": "{\"a\":2,\"b\":3}"}
      }
    ]
  },
  {"role": "tool", "tool_call_id": "c1", "content": "5"}
]
```

① 告诉模型用户想知道什么。② 说明模型请求了哪个函数、传了什么参数。③ 用 `tool_call_id` 标明回答的是哪次请求。同一个函数可能被调用多次，单靠函数名无法区分。

## 如果连续查两座城市呢？

假设用户问「北京和上海今天哪里更适合跑步？」以下天气均为模拟数据。

| 模型请求 | 发出的历史 | 模型返回 | 引擎随后做什么 |
| --- | --- | --- | --- |
| 第 1 次 | ① 用户问题 | ② 查北京天气 | 执行查询，追加③ 北京 25℃、晴 |
| 第 2 次 | ①②③ | ④ 查上海天气 | 执行查询，追加⑤ 上海 32℃、小雨 |
| 第 3 次 | ①②③④⑤ | ⑥ 综合比较后推荐北京 | 返回答案，结束 |

在断点里，三次调用模型前的 `len(history)` 应依次为 **1、3、5**。每次工具调用多两条消息。连续调用 N 次工具再作答，共需 N + 1 次模型请求。上例的输入累计包含 1 + 3 + 5 = 9 条消息实例，重复的历史也算在内。实际 Token 数取决于消息内容、工具描述和编码方式。

## 对照代码，找出循环里缺的部分

| 位置 | 在断点里检查什么 |
| --- | --- |
| [engine.py](../src/agent_harness/engine.py) 的 run | 每轮开始时查看 step 和 history。若每轮都是同一个问题，检查是否漏了追加消息或返回答案。 |
| [deepseek.py](../src/agent_harness/models/deepseek.py) 的 decide | 比较传进来的 history 和发出去的 messages。仅取 history[-1] 会漏掉之前的消息。 |
| [contracts.py](../src/agent_harness/contracts.py) | Call 是待执行请求，Message 是历史记录，Answer 是最终答案。 |
| [手写教程第 5 步](tutorial.md) | 对照完整实现，检查预算判断、调用 ID、消息顺序和退出条件。 |

以下学习版只返回文本，省略输入校验和异常分支。项目的 `engine.run` 将文本、`turn_id` 和调用统计封装为 [EngineResult](../src/agent_harness/harness/result.py)，SDK 保存会话后再返回 `RunResult`。`dispatch` 是[教程第 3 步](tutorial.md)中负责查找、解析和执行工具的函数。

```python
history = [Message("user", prompt)]
for step in range(max_steps):
    # 快照包含目前保留的全部消息，真正的 API 格式转换由 decide 负责。
    decision = model.decide(tuple(history))
    if isinstance(decision, Answer):
        return decision.text

    # 最后一轮还可以回答，但没有下一轮读取新的工具结果。
    if step == max_steps - 1:
        raise RuntimeError("没有剩余轮次读取工具结果")

    # 此处假设已确认 decision 是合法的 Call。
    history.append(Message("assistant", decision.arguments_json,
                           decision.call_id, decision.name))
    result = dispatch(decision, tools)
    history.append(Message("tool", result, decision.call_id, decision.name))
```

### 如何让模型知道有 add 工具？

- 发给模型的 `tools` 是工具描述，包含函数名、用途和参数结构。传给 run 的 `{"add": add}` 是本地函数表。仅注册本地函数，远程模型看不到它。
- 练习时可以关闭思考模式，首轮指定 add，第二轮用 `auto` 允许模型回答。每轮都设为 `required` 会持续要求调用工具。
- 处理返回值时，检查 `finish_reason` 和 `message.tool_calls`。正常文本取 `message.content`，工具请求取 ID、函数名和原始参数。遇到 `length` 时检查输出是否被截断。

参考 [DeepSeek 请求参数](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 和 [工具调用示例](https://api-docs.deepseek.com/zh-cn/guides/function_calling)。

## 复习自测

先口头回答，再展开核对。

<details>
<summary>1. 本地 history 已有三条消息，模型为何仍然只看到最后一条？</summary>

检查适配器是否只用最后一条构造 messages。传给 decide 的元组不会自动变成网络请求，适配器必须逐条转换历史。

</details>

<details>
<summary>2. max_steps=2，第一轮查北京，第二轮还想查上海，怎么办？</summary>

按本教程的预算约定，在执行上海查询前停止。两次串行查询加一次最终回答，至少需要三轮。

</details>

<details>
<summary>3. 上下文太长，可以只保留最后一条工具结果吗？</summary>

要保留当前目标、必要约束和仍需使用的信息。可以摘要较早的已完成对话，保留近期完整消息。裁剪时让工具请求与结果成对出现，避免留下孤立的工具结果。

</details>
