# 从一次模型决策到完整 Agent 循环

[快速复习｜Agent 每轮发送哪些消息？](agent-loop.md)

最终目标是让这行代码返回「结果是 5」，并能解释为什么模型被调用两次、加法只执行一次。

```python
run("2 + 3 等于多少？", DemoModel(), {"add": add}, max_steps=2)
```

本教程实现[架构设计](architecture.md)中的同步单任务引擎。用本地模型替身控制每次决策，断网也能复现所有分支。真实模型的接入边界见最后一节。环境要求见[依赖说明](dependencies.md)。

## 0. 建立基线

> 本教程沿用初版练习工程的 `demo.py`、`test_demo.py` 和测试数量。当前分支的引擎用例见 [test_engine.py](../tests/engine/test_engine.py)，从 `agent-harness/` 运行 `../.venv/bin/python -m unittest tests.engine.test_engine -v` 即可验证。按本教程从头练习时请用独立副本，将新用例写到 `tests/engine/test_engine_basics.py`。其他模块见[测试索引](../../agent-workflow/tests/README.md)。

在同一个终端执行以下命令。后文所有路径相对于 agent-harness，Python 代码块写入标题指定的文件。每次保存后重跑同一条测试命令。

```sh
cd /Users/cliff/workspace/agent-demo/agent-harness
export PYTHONPATH="$PWD/src"
python3 --version
python3 -m agent_harness.demo
python3 -m unittest discover -s tests -v
```

需要 Python 3.11 或更新版本。你应该看到一个名为 add 的 Call，以及 3 项通过、1 项跳过。打开 `test_demo.py`，找到 test_run。现在先保留跳过标记。其余三个测试分别检查决策、工具结果和错误参数，还没有执行引擎。

**练习方法**　每一步先写测试，观察失败原因，再写实现。第 1 步开始新测试文件，后续测试代码一律追加到文件末尾，顶层定义从第 1 列开始。第 2 步重写引擎文件，第 3、4 步添加函数，第 5 步只替换 run。最后附有排错表。

## 1. 先观察模型究竟返回什么

打开 [contracts.py](../src/agent_harness/contracts.py)。把三种数据分开理解。

| 类型 | 谁创建 | 含义 |
| --- | --- | --- |
| Message | 引擎 | 已发生的事，供下一轮读取 |
| Call | 模型适配器 | 请求执行一个工具，参数仍是 JSON 字符串 |
| Answer | 模型适配器 | 已有最终答案，可以停止 |

Model 是 Protocol。任何提供相应 decide 方法的对象都能参与协作，无需继承。类型提示不会在运行时验证模型输出，后面还会手动检查。

### 新建 tests/engine/test_engine_basics.py

写一个能按指定顺序回答的模型。它同时记录每次看到的历史，便于检查循环内部行为。

```python
import unittest
from unittest.mock import Mock

from agent_harness import engine
from agent_harness.contracts import Answer, Call, Message
from agent_harness.demo import add


class ScriptedModel:
    def __init__(self, *decisions):
        # 每次决策消耗一个预设值，问得过多会触发 StopIteration。
        self.decisions = iter(decisions)
        self.seen = []

    def decide(self, history):
        # 保存每轮输入，测试时可以回看模型当时知道哪些信息。
        self.seen.append(history)
        return next(self.decisions)


class ContractTests(unittest.TestCase):
    def test_decision(self):
        call = Call("c1", "add", '{"a":2,"b":3}')
        model = ScriptedModel(call, Answer("5"))
        # 末尾逗号让单条消息组成元组。
        history = (Message("user", "计算"),)
        self.assertEqual(model.decide(history), call)
        self.assertEqual(model.seen, [history])
```

**验证**　运行第 0 步的 unittest 命令，4 项通过、1 项跳过。单元素元组末尾的逗号很重要。试着再调用两次 decide，第三次会触发 StopIteration。这能暴露引擎多问了一轮的问题。实验后撤掉额外调用。

## 2. 先让引擎能直接回答

先处理最短路径，用户输入 → 模型 → 最终答案。把输入检查放在模型调用前，避免无效请求占用预算。Python 中 bool 是 int 的子类，所以这里用精确类型检查排除 True。

### 追加到 tests/engine/test_engine_basics.py

```python
class DirectTests(unittest.TestCase):
    def test_answer(self):
        model = ScriptedModel(Answer("你好"))
        self.assertEqual(engine.run("问候", model, {}, max_steps=1), "你好")
        self.assertEqual(model.seen, [(Message("user", "问候"),)])

    def test_invalid_input(self):
        # 故意不提供决策，非法输入应在调用模型前被拒绝。
        model = ScriptedModel()
        for prompt, limit in [(" ", 1), ("问候", 0), ("问候", True)]:
            with self.subTest(prompt=prompt, limit=limit):
                with self.assertRaises(ValueError):
                    engine.run(prompt, model, {}, max_steps=limit)
        self.assertEqual(model.seen, [])
```

此时应看到占位函数抛出 NotImplementedError。接下来实现单轮版本。

### 整体替换 src/agent_harness/engine.py

```python
import json
from collections.abc import Mapping

from .contracts import Answer, Call, Message, Model, Tool


class ProtocolError(Exception):
    """模型或工具返回了不符合约定的数据。"""


class StepLimitExceeded(Exception):
    """没有剩余轮次读取工具结果。"""


class InvalidArguments(Exception):
    """工具明确拒绝了本次输入。"""


def validate(prompt: str, max_steps: int) -> None:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("请输入非空问题")
    # 精确检查类型，避免 True 被当成一步预算。
    if type(max_steps) is not int or max_steps < 1:
        raise ValueError("max_steps 必须为正整数")


def run(prompt: str, model: Model, tools: Mapping[str, Tool], *,
        max_steps: int = 8) -> str:
    validate(prompt, max_steps)
    history = [Message("user", prompt)]
    # 传入元组快照，后续追加的消息不会出现在这一轮的输入中。
    decision = model.decide(tuple(history))
    if isinstance(decision, Answer):
        return decision.text
    raise ProtocolError("当前版本仅支持直接回答")
```

**验证**　6 项通过、1 项跳过。history 是局部列表，每次 run 都重新创建。传给模型的 tuple 是当时的快照，后续追加消息不会修改旧快照。现有 Message 只有字符串和 None 字段，冻结的数据类足以保护这些字段。

## 3. 把模型提出的调用变成受控的函数调用

沿着一条数据走一遍。模型给出字符串 `'{"a":2,"b":3}'`，json.loads 把它变成字典，双星号展开后相当于调用 `add(a=2, b=3)`。数组也是合法 JSON，却不能用作关键字参数。工具名只能从调用方提供的映射中查找。

### 追加到 tests/engine/test_engine_basics.py

```python
class DispatchTests(unittest.TestCase):
    def test_dispatch(self):
        tool = Mock(return_value="5")
        call = Call("c1", "add", '{"a":2,"b":3}')
        self.assertEqual(engine.dispatch(call, {"add": tool}), "5")
        # 确认 JSON 已展开成具名参数，并且工具只执行一次。
        tool.assert_called_once_with(a=2, b=3)

    def test_rejected_calls(self):
        tool = Mock()
        for name, raw, expected in [
            ("missing", "{}", "UNKNOWN_TOOL"),
            ("add", "{", "INVALID_ARGUMENTS"),
            ("add", "[]", "INVALID_ARGUMENTS"),
        ]:
            with self.subTest(raw=raw):
                call = Call("c1", name, raw)
                self.assertEqual(engine.dispatch(call, {"add": tool}), expected)
        tool.assert_not_called()
```

### 追加到 src/agent_harness/engine.py

```python
def dispatch(call: Call, tools: Mapping[str, Tool]) -> str:
    # 只查找调用方明确注册的工具。
    tool = tools.get(call.name)
    if tool is None:
        return "UNKNOWN_TOOL"
    try:
        args = json.loads(call.arguments_json)
    except json.JSONDecodeError:
        return "INVALID_ARGUMENTS"
    # 数组和标量也能通过 JSON 解析，但不能展开为关键字参数。
    if not isinstance(args, dict):
        return "INVALID_ARGUMENTS"

    try:
        # 例如把字典中的 a 和 b 传给 add(a=2, b=3)。
        result = tool(**args)
    except InvalidArguments:
        # 仅将工具明确拒绝的输入转成错误码，其他异常继续向外抛出。
        return "INVALID_ARGUMENTS"
    if not isinstance(result, str):
        raise ProtocolError("工具必须返回字符串")
    return result
```

**验证**　8 项通过、1 项跳过。Mock 同时验证返回值和真实调用次数。把数组检查临时注释掉，观察双星号展开时报出的 TypeError，再恢复检查。

## 4. 让工具自己验证业务参数

引擎知道参数必须是对象，只有加法工具知道必须提供两个整数。初版 `demo.py` 中的 add 可能因缺字段抛出 KeyError，也会忽略多余字段。为它加一层适配器，显式区分输入错误和程序故障。

### 追加到 tests/engine/test_engine_basics.py

```python
class ArgumentTests(unittest.TestCase):
    def test_schema(self):
        for raw in ['{}', '{"a":true,"b":3}', '{"a":1,"b":2,"c":3}']:
            with self.subTest(raw=raw):
                call = Call("c1", "add", raw)
                self.assertEqual(engine.dispatch(call, {"add": checked_add}),
                                 "INVALID_ARGUMENTS")

    def test_failure_is_visible(self):
        # 程序故障和返回类型错误都应暴露给调用方。
        call = Call("c1", "add", "{}")
        with self.assertRaises(RuntimeError):
            engine.dispatch(call, {"add": Mock(side_effect=RuntimeError())})
        with self.assertRaises(engine.ProtocolError):
            engine.dispatch(call, {"add": Mock(return_value=5)})
```

### 继续追加到 tests/engine/test_engine_basics.py

这个适配器属于示例调用方。练习时先放在测试文件里，实际应用可移到单独的 tools.py。保留原始 demo.py，便于比较两者行为。

```python
def checked_add(**args: object) -> str:
    # 用集合同时检查缺少和多余的字段，再校验数值类型。
    if set(args) != {"a", "b"} or any(type(v) is not int for v in args.values()):
        raise engine.InvalidArguments()
    return add(**args)
```

**验证**　10 项通过、1 项跳过。dispatch 只捕获约定好的 InvalidArguments。若捕获所有 Exception，工具内部故障也会被误报为用户参数问题，模型可能反复重试。

## 5. 闭合循环，让第二轮真正看见第一轮结果

最容易漏掉的是 assistant 的调用记录。只写回数字 5，下一轮就缺少了「哪个工具、哪次调用得到了这个数字」的信息。先用测试固定第二轮应该看到的完整历史。

### 追加到 tests/engine/test_engine_basics.py

```python
class LoopTests(unittest.TestCase):
    def test_history(self):
        raw = '{"a":2,"b":3}'
        model = ScriptedModel(Call("c1", "add", raw), Answer("结果是 5"))
        # wraps 保留真实加法逻辑，同时记录调用次数和参数。
        tool = Mock(wraps=checked_add)
        result = engine.run("计算", model, {"add": tool}, max_steps=2)
        self.assertEqual(result, "结果是 5")
        tool.assert_called_once_with(a=2, b=3)
        user = Message("user", "计算")
        # 分别检查两轮快照，防止第二轮消息污染第一轮历史。
        self.assertEqual(model.seen, [
            (user,),
            (user, Message("assistant", raw, "c1", "add"),
             Message("tool", "5", "c1", "add")),
        ])
```

### 仅替换 src/agent_harness/engine.py 中的 run 函数

保留前面的导入、异常、validate 和第 3 步的 dispatch。下面的 run 是最终版本。先尝试自己写，再逐行对照。

```python
def run(prompt: str, model: Model, tools: Mapping[str, Tool], *,
        max_steps: int = 8) -> str:
    validate(prompt, max_steps)
    # 每次运行独立维护历史和已使用的 ID。
    history = [Message("user", prompt)]
    seen_ids: set[str] = set()

    # 轮次从 1 开始，最后一次决策仍然可以直接回答。
    for step in range(1, max_steps + 1):
        decision = model.decide(tuple(history))
        # 先处理终止条件，避免拿到答案后又调用一次模型。
        if isinstance(decision, Answer):
            if not isinstance(decision.text, str):
                raise ProtocolError("回答必须是字符串")
            history.append(Message("assistant", decision.text))
            return decision.text

        # 类型注解不会自动验证运行时数据，进入工具分支前逐项检查。
        if not isinstance(decision, Call):
            raise ProtocolError("未知决策类型")
        if not all(isinstance(s, str) and s.strip()
                   for s in (decision.call_id, decision.name)):
            raise ProtocolError("调用 ID 和工具名必须为非空字符串")
        if not isinstance(decision.arguments_json, str):
            raise ProtocolError("参数必须以 JSON 字符串传入")
        # 同一个工具可以多次使用，但每次请求必须有独立的 ID。
        if decision.call_id in seen_ids:
            raise ProtocolError("重复调用 ID")
        # 执行前检查预算，避免产生无法交还给模型的工具结果。
        if step == max_steps:
            raise StepLimitExceeded("没有剩余轮次读取工具结果")

        seen_ids.add(decision.call_id)
        # 先记录模型提出的请求，保留原始参数。
        history.append(Message("assistant", decision.arguments_json,
                               decision.call_id, decision.name))
        result = dispatch(decision, tools)
        # 用相同 ID 写回结果或错误码，下一轮模型就能读到它。
        history.append(Message("tool", result, decision.call_id, decision.name))

    raise StepLimitExceeded("决策次数耗尽")
```

**验证**　先确认 11 项通过、1 项跳过。现在删除 `test_demo.py` 中 test_run 上方整行 `@unittest.skip(...)`，重跑应为 12 项全部通过。原示例用的是原始 add，固定参数合法。需要校验任意输入时注册 checked_add。

**在纸上模拟一次**　把断点放在 decide 前面，分别记录 step、len(history)、seen_ids。也可以临时插入 `print(step, len(history), seen_ids)`。

| 位置 | step | 历史长度 | 已处理 ID |
| --- | --- | --- | --- |
| 第一次询问前 | 1 | 1 | 空集合 |
| 第二次询问前 | 2 | 3 | c1 |
| 返回答案前 | 2 | 4 | c1 |

每次工具调用新增两条消息。最后一轮允许直接回答，但不能再执行工具，因为已经没有下一轮读取结果。函数末尾的异常是防御性出口，按当前分支最后一轮一定会返回或抛错。局部 history 在 run 结束后释放，最终回答不会自动成为下次任务的上下文。

## 6. 用失败场景检查引擎是否可靠

成功路径只能证明能算出 5。下面用调用计数检查是否在正确时间停止，用历史快照检查模型能否读到错误并修正。

### 追加到 tests/engine/test_engine_basics.py

```python
class BoundaryTests(unittest.TestCase):
    def test_last_step_has_no_effect(self):
        tool = Mock()
        model = ScriptedModel(Call("c1", "add", "{}"))
        with self.assertRaises(engine.StepLimitExceeded):
            engine.run("计算", model, {"add": tool}, max_steps=1)
        # 即使抛出了异常，也要确认工具没有提前执行。
        tool.assert_not_called()

    def test_duplicate(self):
        tool = Mock(return_value="5")
        call = Call("c1", "add", '{"a":2,"b":3}')
        with self.assertRaises(engine.ProtocolError):
            engine.run("计算", ScriptedModel(call, call), {"add": tool})
        # 首次请求可以执行，重复请求必须被拦截。
        self.assertEqual(tool.call_count, 1)

    def test_recovery(self):
        # 先缺少参数，再用新 ID 提交修正后的请求。
        model = ScriptedModel(
            Call("c1", "add", "{}"),
            Call("c2", "add", '{"a":2,"b":3}'),
            Answer("5"),
        )
        self.assertEqual(engine.run("计算", model, {"add": checked_add},
                                    max_steps=3), "5")
        self.assertEqual(model.seen[1][-1],
                         Message("tool", "INVALID_ARGUMENTS", "c1", "add"))
        self.assertEqual(model.seen[2][-1], Message("tool", "5", "c2", "add"))

    def test_bad_decisions(self):
        for bad in [None, Call("", "add", "{}"), Call("c1", "", "{}")]:
            with self.subTest(bad=bad), self.assertRaises(engine.ProtocolError):
                engine.run("计算", ScriptedModel(bad), {})

    def test_isolation(self):
        call = Call("c1", "add", '{"a":2,"b":3}')
        model = ScriptedModel(call, Answer("5"), call, Answer("5"))
        for prompt in ["第一次", "第二次"]:
            engine.run(prompt, model, {"add": checked_add})
        # 第三次决策属于第二个任务，不应包含第一个任务的历史。
        self.assertEqual(model.seen[2], (Message("user", "第二次"),))
```

**验证**　17 项全部通过。尝试把第 5 步的预算检查移到 dispatch 后，再单独运行下面的命令。即使最终抛出相同异常，assert_not_called 也会发现多执行了一次工具。实验后恢复原来的顺序。

```sh
python3 -m unittest discover -s tests/engine -t . -p test_engine_basics.py -k last_step -v
```

## 7. 脱离测试运行一次

在同一个终端执行。这里用现成的 DemoModel 验证从输入到输出的完整链路。

```sh
python3 - <<'PY'
from agent_harness.demo import DemoModel, add
from agent_harness.engine import run

# 把工具名映射到函数对象，由引擎决定何时调用它。
print(run("2 + 3 等于多少？", DemoModel(), {"add": add}, max_steps=2))
PY
```

预期打印「结果是 5」。把问题换成「7 + 8」仍会得到 5，因为 DemoModel 写死了参数。打开 demo.py 看它如何根据最后一条消息决定下一步。真正计算的是 add，负责把计算结果送回模型的是 run。

## 常见故障

| 现象 | 先检查哪里 |
| --- | --- |
| ModuleNotFoundError | 确认当前目录有 src，重新执行第 0 步的 export |
| 只跑了原来的 4 项 | 检查新文件路径 tests/engine/test_engine_basics.py 和方法名 test_ 前缀 |
| 找不到 dispatch | 第 5 步替换 run 时可能误删了下面的函数 |
| StopIteration | 比较 model.seen 和脚本长度，检查 Answer 分支是否 return |
| 历史长度为 2 | 检查是否同时写入 assistant 和 tool |
| 参数错误直接抛 KeyError | 检查注册的是原始 add 还是 checked_add |
| 一直有 1 项跳过 | 检查第 5 步是否移除了原始测试的跳过装饰器 |

## 下一步自主练习

1. **连续调用两个工具**。注册 add 和 multiply。让模型先算 2 + 3，再算 5 × 4。第二次决策从最后一条 tool 消息读取 5，避免写死中间结果。断言历史长度依次为 1、3、5，最终输出 20。把第一个参数改为 4，最终应变成 28。
2. **替换模型**。在 providers/ 中实现 decide，把历史、工具描述和参数约束转换为供应商请求。用本地响应样本分别测试文本、单次工具调用、多个调用和空响应。后两者应明确拒绝。保持 run 签名和已有测试不变。
3. **识别边界**。当前错误码与正常文本可能重名，后续可用结构化结果区分。步数预算不能终止阻塞调用，网络适配器需要独立超时。调用 ID 只在一次运行中去重。接入有副作用的工具前还需要权限检查、确认和持久化幂等机制。
