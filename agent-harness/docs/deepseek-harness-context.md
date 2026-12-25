# DeepSeek Harness 如何管理和压缩上下文

[动手练习｜从 Harness 的可见历史替换到 Python 增量摘要](context-compressor.md#harness)

[动手练习｜手写 TokenMeter，理解用量校准与压缩阈值](token-meter.md)

[进阶阅读｜DeepSeek Harness 的工具路由与按需加载](deepseek-harness-tool-routing.md)

[返回项目](../README.md) · [先复习 Agent 循环](agent-loop.md) · [跳到离线实验](#lab) · [源码索引](#source)

本文对照 [DeepSeek Harness 提交 9e7a095](https://github.com/deepseek-ai/deepseek-harness/commit/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b)。所有默认值和源码链接均以这个版本为准。流程图归纳了模块协作关系，Python 示例用于理解算法，项目中的引擎仍由你手写。

## 1. 一分钟复习

**本地增量记录事件，每轮把当前有效上下文交给模型。** 可以把本地会话日志想成实验记录，把模型请求想成这一轮准备好的材料。日志里查得到的内容，模型本轮未必看得到。

| 你想知道什么 | 去哪里看 |
| --- | --- |
| 之前究竟发生了什么？ | Session 日志，包含用户输入、模型响应、工具结果和压缩相关事件 |
| 本轮模型能看到什么？ | 当前有效历史、系统指令、运行环境和工具定义组成的请求 |
| 何时该处理过长的历史？ | Token Meter 的测量和当前模型的压缩策略 |
| 如何减少输入？ | 先尝试修剪过长的工具输出，必要时把较早的历史替换为摘要，保留近期原文 |
| 模型如何继续做事？ | 从摘要和近期消息继续决策。需要精确原文时，借助获授权的读取工具重新获取 |

你在 [engine.py](../src/agent_harness/engine.py) 中写的 `model.decide(tuple(history))` 适合先学循环。加入上下文管理后，可以把这一步拆成两步。下面是接口示意，项目尚未提供这些对象。

```python
context = context_manager.build(session)  # 选择本轮要交给模型的信息
decision = model.decide(context)          # 让模型决定下一步
```

## 2. 用一次工具调用看清数据流

假设你让 Agent 查找测试失败原因。第一轮模型请求读取日志，本地工具返回十万行文本，第二轮模型需要定位错误。下图省略流式事件、取消和并发。

```mermaid
sequenceDiagram
    participant E as Agent 循环
    participant S as 本地会话
    participant C as 上下文管理
    participant M as 模型
    participant T as 工具
    E->>S: 追加用户问题
    E->>C: 准备本轮请求
    C->>S: 读取当前有效历史
    C-->>E: 返回系统指令、消息与工具定义
    E->>M: 请求 1
    M-->>E: 请求读取日志，ID 为 c1
    E->>S: 记录调用请求
    E->>T: 读取日志
    T-->>E: 返回长文本
    E->>S: 记录工具结果，关联 c1
    E->>C: 再次准备上下文
    C->>C: 测量压力，按需修剪或压缩
    C-->>E: 返回更新后的有效上下文
    E->>M: 请求 2，含问题及相关工具信息
    M-->>E: 给出结论或请求更多证据
```

两个关键观察点：

1. **模型请求的边界。** [agent.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/src/agent.ts#L425-L460) 刷新运行上下文并追加会话事件。[serialize.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/serialize.ts#L81-L153) 遍历传入的有效历史，组装本次请求的 messages。这里能看到客户端重新构造请求，没有只发最后一条工具结果。
2. **历史的边界。** 工具请求和工具响应靠同一个 ID 关联。若只保留最近一条结果，模型可能看到一段没有来源的日志，接口也可能拒绝缺少对应请求的工具消息。一次模型响应包含多个调用时，要连同对应结果一起考虑。

## 3. 何时触发压缩

[Token Meter](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/README.zh.md) 从持久会话事件重建可见内容，估算 Token 压力。测量本身无需请求模型。文本估算、图片计量和服务端实际用量可能不同，因此仍要处理 API 返回的上下文溢出。

[基础压缩策略](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#调整压缩开始的时机)涉及三项容量。W 是目标模型的上下文窗口，O 是当前请求预留的输出上限，B 是额外安全余量。三者均以 Token 为单位。

| 设置 | 当前版本默认值 | 怎么理解 |
| --- | ---: | --- |
| thresholdRatio | 0.8 | 触发阈值的比例上限，还要检查实际剩余容量 |
| headroomTokens | 65,536 | 在输出预留之外再留出的空间 |
| retainRatio | 0.16 | 以 W − O 为基数计算近期原文预算，可改用绝对值 retainTokens |
| compactionRetries | 1 | 首次压缩后压力仍高时允许的额外尝试次数 |
| maxOverflowRetries | 1 | 已确认上下文溢出时允许的恢复重试次数 |

```text
触发阈值 = floor(min(W × 0.8, W − O − B))
近期原文预算 ≈ (W − O) × 0.16
```

| 示例窗口 W | 输出 O | 余量 B | 比例上限 | 容量上限 | 实际阈值 | 近期预算 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000,000 | 64,000 | 65,536 | 800,000 | 870,464 | 800,000 | 149,760 |
| 128,000 | 16,000 | 65,536 | 102,400 | 46,464 | 46,464 | 17,920 |

第二行说明为什么不能把 80% 写死。若窗口只有 32,768，默认余量已经大于窗口，需要针对该模型调小余量。还要保证容量上限为正，近期保留预算低于触发阈值。近期预算约束的是保留的原文，不是摘要长度，也不是固定保留最近 16% 的消息条数。

## 4. 超过预算后，按什么顺序处理？

以下是启用工具修剪的自动压力处理路径。框架也支持手动压缩、切换模型前的检查以及溢出恢复。不同路径的触发条件有区别。

```mermaid
flowchart TD
    A[测量当前请求压力] --> B{达到策略阈值？}
    B -->|否| R[继续构造模型请求]
    B -->|是| C[若启用修剪，缩短超长工具结果]
    C --> D{重新测量后仍有压力？}
    D -->|否| R
    D -->|是| E{能找到可安全压缩的早期历史？}
    E -->|否| F[停止无效压缩，检查不可分内容和固定开销]
    E -->|是| G[额外调用模型生成摘要]
    G --> H[以摘要替换选中范围，保留近期原文]
    H --> I{重新测量后压力已解除？}
    I -->|是| R
    I -->|否| J{还有重试预算和可压缩内容？}
    J -->|是| E
    J -->|否| F
```

### 4.1 工具结果修剪（Pruning）

[修剪插件](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-tool-result-pruner/README.zh.md)在触发压力处理时，缩短超出预算的工具文本。保留开头、裁剪标记和结尾，原始结果仍在会话日志中。修剪按字符控制长度，所以完成后还要重新测量 Token 压力。如果已足够，就省去摘要请求。

例如日志第一行包含运行命令，末尾包含错误堆栈，首尾可能足以诊断。但若关键异常出现在中间，模型只能看到裁剪标记。此时应让工具按错误码搜索原文件或读取指定行，不能凭摘要还原精确内容。

#### 复习题：第 50,000 行恰好是根因怎么办？

**修剪有损，原文可恢复也不保证当前回答准确。** 假设十万行日志中，第 50,000 行报数据库认证失败，末尾只有重试超时。只给模型首尾，它可能把超时当成根因。此时只能说「可见片段显示超时，根因还需核查」。要求精确计数、全文核验或逐行审计时，也不能用首尾样本替代完整检查。

本项目拟采用以下补读流程，相关接口见第 8 节。它是练习设计，不代表 Harness 会自动完成这些动作。

1. 会话保存工具原文。修剪副本放入明显的省略标记，并记录被修剪的调用 ID。
2. 如果回答依赖被省略的证据，引擎按会话和调用 ID 找到原始结果，在本地搜索首次错误，或按行号分段读取。把命中行、附近上下文和来源交回模型。读取当前文件前还需确认文件版本与当时一致。
3. 若原文已丢失或无法访问，明确说明证据范围。不要用模型生成的摘要补猜缺失内容。

**验收练习**　把唯一的错误码放进第 6 节实验文本的中间。确认修剪副本看不到错误码，原始结果仍可定位，补读片段能带回它。若省略标记也被删除，模型甚至无法察觉证据不全。

### 4.2 历史摘要（Compaction）

[region.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts) 负责选择压缩范围、检查工具配对和记录压缩操作。[summarizer.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts) 负责生成摘要。每次生成摘要都要额外请求模型，带来延迟、费用和遗漏细节的风险。

```text
压缩前    [早期用户目标、探索、测试、已解决问题] [近期工具请求 c7] [结果 c7]
压缩后    [摘要：目标、约束、结论、待办]         [近期工具请求 c7] [结果 c7]
日志中    仍能追溯历史事件和压缩记录
```

好的摘要应保留能指导下一步的事实。例如「已定位到空参数导致失败，尚未验证修复，下一步运行 test_schema」比「处理了测试问题」更有用。文件路径、错误码、测试名值得保留。密钥等敏感值应在交给模型前移除。

**为什么不能直接取 history[-20:]？** 固定条数不能控制 Token 数，还可能把调用和响应分开。选择边界时需要保留完整的调用关系。若所有历史只有一个不可拆分的调用单元，就可能没有安全的压缩范围。系统提示、工具定义等固定开销也无法靠压缩旧对话消除。

### 4.3 超长内容外置（Spill）

[Spill](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/spill/README.zh.md) 可以通过 maxInlineTokens 按需启用。保存超长原文后，给模型返回定位信息和取回指引。若存储失败，该策略保留原始结果。外置发生在工具结果进入上下文的环节，修剪则用于减轻已有上下文的压力。部署时需要确保后续读取工具可以访问相应内容。

### 4.4 手动压缩、溢出与切换模型

- **手动压缩**。可以用 [`/compact`](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/command-compact/README.zh.md) 主动整理会话，例如一个阶段完成后。摘要无法保证保留每个细节。
- **溢出恢复**。即使估算通过，模型服务仍可能拒绝过长请求。[压缩入口](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts#L176-L280) 区分日常压力与已确认的溢出。恢复重试针对模型请求，避免重复执行已经产生副作用的工具。
- **切换模型**。从长窗口模型切到短窗口模型时，应按目标模型的预算检查历史。默认摘要模型通常沿用最近一次给出助手回答的模型，可显式指定摘要模型。详见[模型切换规则](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/README.zh.md#切换模型)。

## 5. 缓存、压缩和记忆分别解决什么？

| 机制 | 解决的问题 | 本轮输入会变短吗？ |
| --- | --- | --- |
| 上下文工程 | 决定如何组织指令、消息、工具和资料 | 取决于选取策略 |
| 滑动窗口 | 保留最近一段完整对话 | 丢弃早期内容时会 |
| 历史压缩 | 用较短摘要承接早期工作 | 有效压缩后会 |
| 前缀缓存 | 服务端可能复用相同请求前缀的计算 | 不会，仍需满足窗口限制 |
| 会话持久化 | 重启后恢复同一会话，追溯原始事件 | 存储本身不会 |
| 长期记忆 | 跨任务提取并按需检索有用知识 | 召回内容也会占用预算 |

以连续三次请求为例，客户端依次构造 `[A B C]`、`[A B C D E]`、`[A B C D E F G]`。公共前缀可能被服务端复用。前缀被改写后，后续命中情况也可能变化。不能靠缓存解决超窗。

在[本项目保存的 DeepSeek 响应](../src/agent_harness/models/docs/deepseek.md)中可查看 prompt_cache_hit_tokens 与 prompt_cache_miss_tokens。那次请求分别为 0 和 12，只代表那一次观测。缓存是服务端行为，不能从客户端构造消息这一点推断实际命中率。滑动窗口和跨任务记忆列在这里用于概念比较，不代表该版本默认启用了独立的同名插件。

<a id="lab"></a>
## 6. Python 离线实验：同一份历史，两种压缩路径

把下面整段保存为临时文件 `context_lab.py`，运行 `python3 context_lab.py`。只需要 Python 3.11+ 标准库，不调用 API。

第一部分用真实预算公式。第二部分用字符数代替 Token、预写摘要代替模型，便于手算。每个元组是一个已完成的交互单元，切分时整个保留或整个移入摘要范围。生产代码还需处理多工具配对、消息格式开销、摘要失败和预算重试。

```python
from dataclasses import dataclass, replace
from math import floor


def budget(window, output, headroom=65_536):
    if window <= 0 or output < 0 or headroom < 0:
        raise ValueError("容量参数无效")
    threshold = floor(min(window * 0.8, window - output - headroom))
    retain = floor((window - output) * 0.16)
    if threshold <= 0 or retain >= threshold:
        raise ValueError("请检查模型窗口、输出上限和余量")
    return threshold, retain


@dataclass(frozen=True)
class Msg:
    role: str
    text: str
    call_id: str = ""


def size(groups):
    # 实验只数正文字符，不能用于预测真实请求费用。
    return sum(len(m.text) for group in groups for m in group)


def prune(msg):
    if msg.role != "tool" or len(msg.text) <= 21:
        return msg
    # 创建副本，保留角色和调用 ID，不改动原始日志。
    return replace(msg, text=msg.text[:10] + "…" + msg.text[-10:])


def summarize(older):
    # 离线替身，仅适用于本例。真实实现会将 older 交给摘要模型。
    assert older and older[0][0].text.startswith("定位失败")
    return Msg("user", "摘要：定位失败，已排除依赖问题。")


def build(groups, threshold, retain):
    if size(groups) < threshold:
        return "原文", groups

    current = [tuple(prune(m) for m in group) for group in groups]
    if size(current) < threshold:
        return "仅修剪", current

    # 从末尾按完整交互单元保留近期历史。至少留下最新一组。
    split = len(current) - 1
    while split > 0 and size(current[split - 1:]) <= retain:
        split -= 1
    if split <= 0:
        raise ValueError("找不到安全压缩范围")

    summary = summarize(current[:split])
    result = [(summary,), *current[split:]]
    if size(result) >= threshold:
        raise ValueError("摘要后仍然过长，请缩小工具输出或调整预算")
    return "修剪后摘要", result


history = [
    (Msg("user", "定位失败"), Msg("assistant", "已排除依赖问题。" * 10)),
    (Msg("assistant", "读取日志", "c1"), Msg("tool", "A" * 500, "c1")),
]

assert budget(1_000_000, 64_000) == (800_000, 149_760)
assert budget(128_000, 16_000) == (46_464, 17_920)

for limit in (600, 150, 65):
    mode, context = build(history, threshold=limit, retain=30)
    print(limit, mode, size(history), "->", size(context))
    assert [m.call_id for m in context[-1]] == ["c1", "c1"]
    assert len(history[-1][-1].text) == 500
```

### 预期输出

```text
600 原文 588 -> 588
150 仅修剪 588 -> 109
65 修剪后摘要 588 -> 41
```

**断点练习**。在 `current = ...` 后观察原文与修剪副本，在 `summary = ...` 前观察 split。把阈值改为 35，确认程序明确报告摘要后仍然过长。想进一步实验，可以将错误码放在 500 个字符的中间，观察首尾修剪造成的信息损失。

<a id="source"></a>
## 7. 源码阅读路线

| 顺序 | 打开文件 | 带着什么问题读 |
| --- | --- | --- |
| 1 | [Agent Loop 概览](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/README.zh.md) · [agent.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/src/agent.ts) | 一轮中何时更新会话、请求模型、执行工具？ |
| 2 | [Session 持久化](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/session/README.zh.md) · [上下文插件](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/context/README.zh.md) | 重启后如何恢复历史？工作区指令如何进入会话？ |
| 3 | [DeepSeek 请求序列化](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/serialize.ts#L81-L153) | history 如何变成请求里的 messages？ |
| 4 | [Token Meter](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/token-meter/README.zh.md) · [压缩模块总览](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/README.zh.md) | 谁负责测量，谁决定是否处理？ |
| 5 | [策略配置](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/config.ts) · [压缩入口](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/index.ts) | 搜索 headroomTokens 和 compactIfNeeded，跟踪压力判断与恢复。 |
| 6 | [修剪实现](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-tool-result-pruner/src/index.ts) · [范围选择](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/region.ts) · [摘要生成](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/compaction-basic/src/summarizer.ts) | 哪些操作需要请求模型？工具配对在哪里受到保护？ |
| 7 | [Spill 存储](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/spill/README.zh.md) · [手动压缩](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/compaction/command-compact/README.zh.md) | 什么时候值得保留外部原文？什么时候主动整理上下文？ |

<a id="roadmap"></a>
## 8. 你的 Agent 项目应该如何演进？

以下是本项目的学习路线。已有的模型和引擎代码保留原状。新增接口沿用 [contracts.py](../src/agent_harness/contracts.py) 的 Protocol 风格，方法体用 `...` 占位。它们用于约定参数和返回值，不能直接实例化。实现类可以使用不同的类名，只要方法签名符合约定即可。

### 8.1 目录与职责

```text
src/agent_harness/
├── contracts.py             # Message、Call、Answer、Model、Tool
├── engine.py                # run 负责循环与停止条件
├── models/
│   └── deepseek.py          # DeepSeekModel 负责请求与响应转换
├── tools/
│   ├── registry.py          # ToolRegistry 工具注册表
│   └── calculator.py        # Calculator 加法工具
├── context/
│   ├── manager.py           # ContextManager 构建本轮消息
│   ├── token_meter/         # 计量协议、工厂及分词器适配器
│   ├── summary/             # 摘要策略、协议及 DeepSeek 适配器
│   ├── pruner.py            # ToolResultPruner 修剪
│   └── window.py            # SlidingWindow 选择近期消息
├── session/
│   ├── session.py           # Session 会话历史
│   └── store.py             # SessionStore 存取会话
└── memory/
    ├── memory.py            # Memory 保存和移除知识
    └── retriever.py         # MemoryRetriever 按需检索
```

### 8.2 按数据流阅读接口

| 接口 | 方法 | 后续手写时的衔接点 |
| --- | --- | --- |
| [ToolRegistry](../src/agent_harness/tools/registry.py) | register、tools、schemas | 一份注册记录分别生成 run 使用的本地函数表和模型读取的工具描述 |
| [Calculator](../src/agent_harness/tools/calculator.py) | `__call__` | 将实现类的实例注册为 add，接收整数 a 和 b，返回文本 |
| [Session](../src/agent_harness/session/session.py) | append、snapshot、tool_result | 保留原始消息，按会话内唯一调用 ID 找回原始工具结果 |
| [SessionStore](../src/agent_harness/session/store.py) | save、load | 跨进程恢复同一会话，找不到时由调用方决定是否创建 |
| [ContextManager](../src/agent_harness/context/manager.py) | build | 接受会话、可用消息预算和可选记忆，返回 Model.decide 所需的元组 |
| [TokenMeter](../src/agent_harness/context/token_meter/base.py) | count | 在修剪与摘要前后计量，外部工具定义和输出预留由调用方先扣除 |
| [ToolResultPruner](../src/agent_harness/context/pruner.py) | prune | 返回消息副本与被修剪的调用 ID，供引擎判断是否需要补读 |
| [SlidingWindow](../src/agent_harness/context/window.py) | split | 返回早期和近期两组消息，保持工具调用配对 |
| [ContextCompressor](../src/agent_harness/context/summary/compressor.py) | summarize | 只对早期范围生成一条摘要，与近期原文重新组合 |
| [Memory](../src/agent_harness/memory/memory.py) | remember、forget | 按作用域管理可长期保留的知识，记录来源会话 |
| [MemoryRetriever](../src/agent_harness/memory/retriever.py) | retrieve | 取回相关文本，交给 build 并计入本轮预算 |

### 8.3 推荐实现顺序

先读消息和模型协议，完成 Agent Loop 与 Tool Calling。接着实现 Session 和持久化，再依次加入 Token 计量、工具修剪、滑动窗口与摘要。最后做长期记忆与检索。SubAgent 留作后续独立练习，本次目录不包含子智能体。

第 6 节实验把多个职责放在一个函数里便于观察。拆分时，size 对应 TokenMeter，prune 对应 ToolResultPruner，split 的选择过程对应 SlidingWindow，summarize 对应 ContextCompressor。ContextManager 负责协调这些步骤。实验按字符计量，新接口明确区分字符与 Token。


先完成[手写教程第 5 步](tutorial.md)的工具循环，再按下表增加能力。每次只改变一项，便于判断效果。

| 练习 | 验收方法 |
| --- | --- |
| 将 session 和 context 分开 | 构造模型请求后，原始工具结果和调用 ID 保持不变 |
| 增加预算和修剪 | 输入足够短时不修剪，修剪后压力解除时不调用摘要模型 |
| 引入摘要 | 用假模型记录调用次数，验证只总结旧范围，近期请求和结果同时保留 |
| 模拟超窗 | 重试有上限，同一工具没有重复执行，失败后仍可检查原始日志 |
| 增加会话存储 | 重启后可以恢复有效历史，也能定位原始工具结果 |

### 合上文档前的三个问题

<details>
<summary>本地保存了 100 条事件，下一轮模型一定会看到 100 条消息吗？</summary>

不会。会话事件还包含状态变化等信息，旧对话也可能已由摘要承接。要看本轮请求真正组装出的消息。
</details>

<details>
<summary>为什么工具结果修剪后要再测量一次？</summary>

首尾裁剪使用字符预算，不能准确代表 Token 变化。重新测量可判断是否值得再付出一次摘要请求的成本。
</details>

<details>
<summary>如果只有一份超大工具定义占满了窗口，多做几次摘要会有帮助吗？</summary>

压缩对话无法缩短固定工具定义。应精简描述、按任务选择工具或换用更大窗口，并重新计算输出预留。
</details>
