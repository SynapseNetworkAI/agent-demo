# DeepSeek Harness 如何决定把哪些工具交给模型？

[项目首页](../README.md) · [Agent 循环](agent-loop.md) · [上下文与压缩](deepseek-harness-context.md) · [本项目 DeepSeek API](../src/agent_harness/models/deepseek-api.md)

源码基准为 [deepseek-ai/deepseek-harness 的 9e7a095](https://github.com/deepseek-ai/deepseek-harness/commit/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b)，与上下文管理笔记一致。以下讨论该版本的基础配置和核心调用路径。不同部署可用插件、预设或自定义注册表改变行为。

## 1. 先回答三个问题

**问北京气温时，谁决定选天气工具？** 在默认 Native 路径中，Harness 先确定当前 Agent 在这一步能看到哪些工具，模型结合问题、历史和工具描述决定调用哪个，也可以直接回答。随后框架按名称查找工具、检查权限并执行。

**会把注册的工具全部传给模型吗？** 如果当前 Agent 能看到全部工具，Native 路径就会声明全部可见工具。子 Agent 的作用域、插件是否启用、服务是否就绪等因素可以缩小集合。检查的默认路径中没有发现一个每轮先对用户问题做 Embedding 并筛选 Top K 工具的通用步骤。

**工具多会不会增加 Token？** 会。工具名称、描述、参数结构和额外指引都可能占用输入预算。工具的 Python 或 TypeScript 函数体不会随普通函数声明发给模型。工具定义、工具执行结果、缓存命中量应分开观察。

| 决策 | 主要负责人 | 关键问题 |
| --- | --- | --- |
| 可见性 | 作用域、插件、根注册表 | 哪些能力可以展示给当前 Agent？ |
| 选择 | 模型 | 根据本轮任务请求哪些工具？ |
| 分发与授权 | Harness | 名称能解析到本步骤声明的定义吗？操作是否允许？ |
| 声明如何发送 | LLM 适配器 | 模型协议是否支持历史中的工具更新和延迟加载？ |

## 2. 一条请求的源码路径

假设有 read_file、web_search 和 write_file，用户问「查北京当前气温」。下图是 Native 路径的简化示例，名称和候选集合用于教学。

```mermaid
flowchart TD
    A[插件注册工具] --> B[按当前 Agent 作用域解析可见集合]
    B --> C[ToolStep.capture 固定本步骤声明]
    C --> D[组装工具描述和输入参数 Schema]
    U[用户问题与会话历史] --> E[适配器构造模型请求]
    D --> E
    E --> F{模型返回什么？}
    F -->|文本| G[交给循环判断是否结束]
    F -->|请求 web_search| H[核对名称与本步骤工具定义]
    H --> I{权限、参数与执行条件满足？}
    I -->|否| J[拒绝、请求批准或返回错误]
    I -->|是| K[执行工具并处理结果]
    K --> L[结果按调用 ID 写回会话]
    L --> B
```

### 第一步：工具先注册，再按作用域解析

插件作者通过 defineTool 描述工具，用 ctx.tools.register 注册。工具定义包含名称、用途、输入约束及本地执行逻辑。注册表也能通过 include 引入其他注册表。对外投影时只取模型所需的描述字段。

- [注册与提示词组装](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/index.ts#L145-L197) 和 [Schema 投影](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/schema.ts#L648-L652) 展示了可执行定义如何变成供模型读取的数据。
- [作用域过滤](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/index.ts#L71-L79) 对继承来的工具应用 allow 和 deny。若配置了 allow，名称必须在其中；命中 deny 则被排除。多条限制都要通过。当前作用域自己注册的工具不能简单套用「过滤全部工具」的理解。
- [原生注册表](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/native-registry.ts#L7-L34) 负责按名称取一个定义或列出当前作用域的全部定义。它的 getAll 接收 scope，没有用户问题参数。

举例，父层提供 read_file、web_search、write_file。子层只允许继承前两个，且没有其他本地注册。此时即使用户提到写文件，模型可见集合仍只有前两个。真正执行前还需要策略检查。

### 第二步：固定本轮工具集合

[agent.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/src/agent.ts#L295-L311) 在组装提示词时取得 ToolStep。[step.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/step.ts#L26-L47) 中的核心语句是：

```typescript
return new ToolStep(agent, resolveToolList(tools.getAll(agent)))
```

可以把 ToolStep 理解为这一轮的声明快照。它记住的是定义本身。若请求发出后同名工具被另一个实现替换，旧请求不能仅凭名字调用新实现。下一步会重新取当前集合。

### 第三步：组装模型请求

[构造请求](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/src/agent.ts#L639-L684) 时会处理当前工具及相对上一轮的变化。[DeepSeek 请求序列化](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/serialize.ts#L157-L169) 把工具转换为 name、description、input_schema，必要时附加 defer_loading。

这里使用的是 **DeepSeek Messages 协议**。你的 [deepseek.py](../src/agent_harness/models/deepseek.py) 使用 OpenAI SDK 的 Chat Completions 接口。二者的字段结构不同，不能把 input_schema、tool_addition 或 defer_loading 直接复制到现有请求。

### 第四步：模型决定调用后，框架再次核对

[执行入口](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/agent-loop/src/agent.ts#L568-L580) 将工具调用与本步骤的 toolStep 一同交给执行器。[注册表检查](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/index.ts#L559-L575) 同时核对当前根注册表解析出的定义和步骤声明。框架还处理参数、允许／拒绝／询问策略、取消、超时与结果校验。详见[执行流水线](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/src/pipeline.ts)及[工具模块说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tools/README.zh.md)。

可见性不能代替授权。例如允许模型看到 write_file，具体路径仍可能需要审批。模型生成了未声明工具名，也不能直接用字符串从全局环境找函数执行。

## 3. 两种根注册表

[基础配置](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/bundle/base/cordis.patch.yml#L532-L543) 挂载 tools 与 Native，PTC 标记为 disabled。其他配置可以改变选择。

| 维度 | [Native](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tool-registry-native/README.zh.md) | [PTC，程序化工具调用](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/core/tool-registry-ptc/README.zh.md) |
| --- | --- | --- |
| 直接入口 | 各个可见工具 | PTC 根注册表提供 run_code |
| 模型如何表达意图 | 生成工具名和结构化参数 | 生成程序，通过生成的 SDK 调用作用域内工具 |
| 能力说明放哪里 | 工具声明及相关提示词 | 程序入口声明和系统提示词里的 SDK 说明 |
| 并发 | 并行安全的调用可重叠，独占调用形成屏障 | 根程序串行，内部子调用受并发和调用额度限制 |
| 适合学习的重点 | 作用域、工具选择、调用结果回传 | 一段程序编排多个操作，控制中间结果 |

**只看到一个 run_code 入口，不代表只花一个工具的 Token。** 模型仍需了解 SDK 能力。评估时要计入系统提示、工具说明、程序文本、结果和总轮次。

## 4. 两个真实的动态选择案例

### 子 Agent 限制继承工具

[child-agent.ts](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/subagent/subagent/src/child-agent.ts#L211-L224) 在存在 toolFilter 时对孩子的上下文调用 tools.restrict。该文件还说明了冷恢复场景下重新应用历史限制的用途。这里的过滤依据来自作用域配置，不能据此推断系统先对用户问题做了分类。

### Web 搜索提供方未就绪

[Web 工具说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/web/tool-web/README.zh.md#L202-L210) 记录了一个更直观的例子。检查发现对应提供方未就绪后，相关工具的 Schema 和提示词指引都会撤下，PTC 程序也无法绑定它。提供方恢复后，工具可以重新加入。

| 同一句用户问题 | 可见集合示意 | 可能结果 |
| --- | --- | --- |
| 查询北京气温，搜索可用 | read_file、web_search | 模型可能请求 web_search |
| 查询北京气温，搜索不可用 | read_file | 缺少实时来源，应说明限制；强行请求已撤下工具会失败 |
| 搜索恢复后再询问 | read_file、web_search | 新步骤可再次声明搜索工具 |

注意区别：你之前在 DeepSeek API 里看到的 server_tool_calls 是供应商服务端工具记录。这里的 web_search 是 Harness 管理的工具。不能靠 API 的联网次数判断本地注册表里有多少工具。

## 5. 工具列表改变后，Token 与缓存如何处理？

先区分三件事：本轮有效工具、网络请求里携带的定义、模型实际如何加载它们。支持增量激活的协议仍可能在请求体包含完整 Schema。只看到请求中的 JSON，不能断言只计费新增的几个 Token。

[项目的模型目录](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/models.ts#L8-L23) 为 deepseek-flash 标注 toolUpdate 为 addition-only。另一个目录条目未声明相同能力，部署还可以覆盖目录。具体行为由路由能力与会话历史共同决定。

| 模式 | 工具变更如何表达 |
| --- | --- |
| leading-only 或不支持更新 | 使用当前有效工具列表。工具变化可能使声明位置之后的前缀缓存无法复用 |
| addition-only | 已有工具基线下可延迟声明新增工具，在历史中通过引用激活。移除工具或从空集合首次新增时需要重建基线 |
| in-history | 支持在历史中表达增加和移除，旧声明可能保留以复现当时的工具状态。它不等于当前依然允许调用 |

例如原来只有 A，后来增加 B，再移除 A。以具备完整工具历史的 addition-only 路由为例：

```text
步骤 1   有效工具 A       基线为 A
步骤 2   有效工具 A、B    B 可以带延迟标记，历史中追加激活 B 的引用
步骤 3   有效工具 B       发生移除，按当时可用声明重建基线
```

[projectToolUpdates](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm/src/content.ts#L300-L415) 负责按路由能力转换声明与更新历史。[DeepSeek 序列化](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm-deepseek/src/serialize.ts#L91-L105) 将相应的内部消息转换为协议字段。历史不足时存在回退路径，详见 [LLM 模块工具更新说明](https://github.com/deepseek-ai/deepseek-harness/blob/9e7a0955611d0ce6ad198b8b750cbb90ee1d120b/packages/llm/llm/README.zh.md#L187)。

**延迟加载与语义检索回答不同问题。** 前者处理定义何时生效，后者按用户意图决定推荐哪些候选工具。发现 defer_loading 字段，不能推导出系统运行了向量搜索。

### 给自己做一次成本估算

假设每个工具描述平均 200 Token，每轮都完整加载，连续请求 5 轮。50 个工具对应约 50,000 个累计输入 Token，5 个工具约 5,000 个。这是工具声明的教学估算，不是 Harness 实测，也不等于单轮占用或实际费用。

实际对照实验应保持模型、问题、历史、工具顺序和采样设置相同，只更换候选集合。分别记录输入 Token、缓存命中与未命中、额外检索轮次、选对工具的比例及总延迟。若每轮动态更换工具会破坏缓存，少发几个 Schema 也可能没有节约总成本。

## 6. 用 Python 离线复现作用域与步骤快照

这是独立的教学实验，不调用模型，不修改项目接口。它只模拟一层继承过滤与工具定义身份检查。省略插件生命周期、实际审批、执行和工具更新协议。将整个代码块保存为 routing_demo.py，用 Python 3.11+ 运行。

```python
from dataclasses import dataclass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str


def capture(parent, allow, deny):
    # 这里只处理继承工具。空白名单与没有配置白名单含义不同。
    return {
        name: tool for name, tool in parent.items()
        if (allow is None or name in allow) and name not in deny
    }


def resolve(name, step, current):
    # 已撤下、未在本步声明，或者同名但实现被替换，都不能继续。
    tool = current.get(name)
    if tool is None or step.get(name) is not tool:
        raise LookupError(name)
    return tool


parent = {
    "read_file": Tool("read_file", "读取文件"),
    "web_search": Tool("web_search", "搜索网页"),
    "write_file": Tool("write_file", "写入文件"),
}
deny = {"write_file"}
step = capture(parent, None, deny)
print("本轮声明", list(step))
# 假设模型读到北京气温问题后请求 web_search。
assert resolve("web_search", step, step) is parent["web_search"]
assert capture(parent, set(), set()) == {}

# 模型生成回答期间，搜索插件被同名的新实现替换。
parent["web_search"] = Tool("web_search", "搜索网页")
current = capture(parent, None, deny)
for name in ("write_file", "web_search"):
    try:
        resolve(name, step, current)
    except LookupError:
        print("拒绝旧步骤调用", name)
    else:
        raise AssertionError("未拦截不可用工具")

# 新一步重新声明，新的搜索工具可以被解析。
next_step = capture(parent, None, deny)
print("新步骤可解析", resolve("web_search", next_step, current).name)
```

预期输出：

```text
本轮声明 ['read_file', 'web_search']
拒绝旧步骤调用 write_file
拒绝旧步骤调用 web_search
新步骤可解析 web_search
```

把 is not 改为 != 再试一次。数据类的字段值可以完全一样，但对象代表两次不同的注册。此时测试应暴露旧步骤误接纳同名新定义的问题。

## 7. 在你的 agent-harness 里怎么学？

| 对照项目 | 建议练习 | 验收点 |
| --- | --- | --- |
| [ToolRegistry](../src/agent_harness/tools/registry.py) | 从同一个可见集合创建本地映射和模型 Schema | 两边工具名对得上，模型看不到函数实现 |
| [Model 协议](../src/agent_harness/contracts.py) 与 [DeepSeekModel](../src/agent_harness/models/deepseek.py) | 当前 decide 只收历史。先在适配器初始化时注入固定工具描述，动态选择时再同步调整协议和实现 | 用户问题来自历史，候选工具来自注册表，二者职责清晰 |
| [run](../src/agent_harness/engine.py) | 每轮记录候选名称、模型选择、调用 ID 和执行结果 | 未声明名称和失效定义不能执行，工具结果和调用 ID 对应 |
| [ContextManager](../src/agent_harness/context/manager.py) | 计算可用消息预算前先扣除工具与其他固定输入开销 | 工具增加时能观察到留给历史的空间减少 |

先实现 3～5 个工具的 Native 风格流程，再增加按角色、任务模式或服务状态过滤。工具规模变大后，可把关键词、向量 Top K 或 search_tools 做成对照实验。这些是对你项目的扩展建议，未在上述默认调用链中确认它们是内置步骤。

**复习自测**：同一个问题在两次请求中工具列表不同，先检查哪些因素？先查 Agent 作用域、插件状态、提供方就绪情况和注册表变化，再查模型路由与历史投影。若工具列表相同但选择不同，再看模型收到的完整问题、历史、工具描述与采样设置。
