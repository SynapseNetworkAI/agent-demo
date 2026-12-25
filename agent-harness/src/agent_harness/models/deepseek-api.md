# DeepSeek Chat Completions API 中文速查与 Agent 实战

适用于 [deepseek.py](deepseek.py) 使用的 Chat Completions 接口。对照 [DeepSeek 官方参数表](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 和 [联网工具指南](https://api-docs.deepseek.com/zh-cn/guides/web_tools/)。文中 Python 字典用 # 写注释，发送原始 JSON 时不能带注释。模型支持范围和默认值可能更新。

## 1. 先看「北京温度是多少」为什么没查到

这次返回了部分自然语言回答，API 已经成功生成内容。**获取实时数据的能力、思考模式和输出长度是三个独立问题。**

| 观察 | 如何解读 | 下一步 |
| --- | --- | --- |
| 请求有 tool_choice="auto"，没有 tools | auto 允许模型从已声明的工具里选择。没有提供工具，模型无法调用本地天气函数，也没有启用内置检索 | 声明联网搜索，或注册能取得实时观测值的天气函数 |
| thinking.type="disabled" | 关闭思考仍能使用工具。打开思考也不会自动获得实时天气 | 普通搜索可继续关闭思考 |
| message.tool_calls=null | 这次没有要求客户端执行函数。判断服务端搜索还要看服务端工具记录和引用 | 检查 server_tool_calls、annotations、usage.server_tool_use |
| refusal=null | 该字段没有结构化拒绝信息。正文中的能力限制说明不能当成接口拒绝码 | 看正文与结束原因 |
| prompt_tokens=8，completion_tokens=32，total_tokens=40 | 输入 8，生成 32，共 40。输出恰好到了代码设置的上限 | 把 max_tokens 从 32 调到例如 512 或 1024 |
| finish_reason="length" | 回答可能被截断。一般还要排查上下文窗口，这次首先检查 32 的上限 | 不要将残缺的 JSON 参数交给工具执行 |

**只提高 max_tokens 会让回答有更多空间，不会接入天气数据。** 要求精确气温时，还要检查地点、单位、观测时间和来源。搜索到的日最高温或昨日数据不能当成当前值。

## 2. 五种 role 有什么区别？

role 标记消息来源和用途，content 承载内容。模型看到同一句「现在是 25℃」，来自 user 时是用户提供的说法，来自 assistant 时是先前回答，来自 tool 时是工具报告的结果。角色本身不能保证内容准确。

| 官方名称 | role 字面值 | 谁提供 | 何时放入 messages | 例子 |
| --- | --- | --- | --- | --- |
| System message | system | 应用开发者 | 通常放开头，定义稳定的任务规则 | 缺少实测数据时说明无法核实，不要编造数值 |
| User message | user | 用户或代表用户的应用 | 提出具体问题或追加要求 | 现在北京气温多少？ |
| Assistant message | assistant | 模型，后续由客户端回传 | 记录先前回答或模型提出的调用请求 | 请求 get_weather，参数 city 为北京 |
| Tool message | tool | 你的工具执行器 | 在对应的 assistant 调用之后，报告执行结果 | 返回带时间的气温数据，并用 tool_call_id 关联请求 |
| Latest reminder message | latest_reminder | 应用提供的当前环境信息 | 紧挨所属 user 消息之前，其他位置会报 400 | 日期、星期、位置、平台、语言 |

### 2.1 角色与字段逐项对照

- **system** 必填 role 和字符串 content。可选 name，用来标记参与者。稳定的规则放这里。网页、日志、用户输入等未经信任的内容不应提升为系统指令。
- **user** 必填 role 和 content。content 可以是字符串或内容块列表。name 可选。用户所在地与提问地点可以不同。
- **assistant** 必填 role。content 是字符串或 null，发起函数调用时正文可以为空。name 可选。回传调用时要保留 tool_calls 及其 ID。server_tool_calls 是 DeepSeek 服务端工具记录，按接口要求原样回传。
- **tool** 必填 role、content 和 tool_call_id。content 支持字符串或内容块列表。tool_call_id 必须取自对应的 assistant.tool_calls[i].id，不能使用响应顶层 id，也不能填函数名。
- **latest_reminder** 必填 role 和字符串 content。按「日期,星期,地点,平台,语言」的顺序用英文逗号分隔。它是 DeepSeek 扩展，不能随意写成「请记住以上要求」。没有可靠元信息时可省略。只传任务需要且允许披露的位置精度。

下面是示例请求中的消息顺序。日期和地点是演示值，实际使用时按用户环境构造。

```python
messages = [
    {"role": "system", "content": "只报告能核实的气温，并注明观测时间。"},
    # 这条元信息归属于紧随其后的用户问题。
    {"role": "latest_reminder", "content": "2026-12-20,星期日,上海,Web,中文"},
    {"role": "user", "content": "北京现在多少度？"},
]
```

用户在上海也能问北京天气。即使元信息写着北京，它也没有提供气象观测值。本项目 [Message](../contracts.py) 目前只声明了四种通用角色。接入第五种角色时可在 DeepSeek 适配器组装请求的环节插入，避免把供应商扩展写入通用协议。OpenAI SDK 的类型提示也可能不包含此角色。

### 2.2 user 和 tool 的多模态 content

纯文本直接传字符串。内容块列表中每一项用 type 决定其余字段。

| 块类型 | 嵌套参数及说明 |
| --- | --- |
| text | text 必填，内容是文本字符串 |
| image_url | image_url.url 必填，提供图像地址或支持的数据 URL。image_url.detail 可选 low、high、original、auto，用于控制图像细节 |
| file | file.file_id 指向已上传文件，file.file_data 可放支持的图片 Base64 数据 URL，两者互斥。file.filename 是文件名 |

### 2.3 assistant 的扩展字段

| 字段 | 用法 |
| --- | --- |
| prefix | Beta 前缀续写开关。指定最后一条 assistant 内容供模型续写，使用官方 Beta 端点。普通多轮聊天无需开启 |
| reasoning_content | 模型返回的推理字段，与最终正文分开。思考模式涉及工具调用时按官方要求保留相关消息；前缀续写时遵循 prefix 的专用限制 |
| tool_calls | 客户端函数调用数组，每项包含 id、type、function.name 和 function.arguments |
| server_tool_calls | 服务端执行工具的记录，不能当成本地函数再执行一次 |

## 3. 方案 A：让 DeepSeek 在服务端搜索

适合先验证「不思考也能搜索」。[联网工具指南的 Chat Completions 章节](https://api-docs.deepseek.com/zh-cn/guides/web_tools/) 指定使用 deepseek-flash。下面通过 OpenAI SDK 的 extra_body 传入 DeepSeek 特有字段，避免标准工具类型提示不认识扩展类型。运行会发出真实请求，可能产生费用。

```python
import os
from openai import OpenAI

client = OpenAI(
    api_key=os.environ["DEEPSEEK_API_KEY"],  # 本地环境变量，勿写进源码
    base_url="https://api.deepseek.com",     # SDK 负责补上 /chat/completions
    timeout=60.0,                           # 客户端请求超时，单位秒
)

response = client.chat.completions.create(
    model="deepseek-flash",                 # 支持该联网工具的模型
    messages=[
        {"role": "system", "content": "无法核实实时观测值时请明确说明。"},
        {"role": "user", "content": "请联网查北京当前气温，给出观测时间、单位和来源。"},
    ],
    max_tokens=1024,                        # 为正文和引用预留空间
    temperature=0,                          # 降低非思考模式的采样随机性
    stream=False,                           # 一次接收完整响应
    tool_choice="auto",                     # 模型判断是否需要搜索
    extra_body={                            # SDK 合并到 HTTP 请求体顶层
        "thinking": {"type": "disabled"},   # 关闭思考仍可使用普通搜索
        "tools": [{"type": "deepseek_web_search"}],  # 显式声明服务端搜索
    },
)
data = response.model_dump()                # 转成 Python 字典，方便看扩展字段
if not data.get("choices"):
    raise RuntimeError("未获得候选回答，请检查 API 错误信息")
choice = data["choices"][0]
message = choice["message"]
print("结束原因", choice["finish_reason"])
print("正文", message.get("content"))
print("引用", message.get("annotations"))
print("服务端工具记录", message.get("server_tool_calls"))
print("工具次数", (data.get("usage") or {}).get("server_tool_use"))
```

HTTP 层对应 `POST https://api.deepseek.com/chat/completions`，请求头使用 `Authorization: Bearer <API_KEY>` 与 `Content-Type: application/json`。api_key、base_url、timeout 是客户端配置。extra_body 是 SDK 的传参方式，原始 JSON 请求中直接写 thinking 和 tools。不要在两处重复传 tools。

**如何验收？** 能拿到正文只证明模型生成了文本。查看搜索次数、抓取次数、引用和来源时间，再判断能否称为实时温度。内置工具由服务端执行，可以在同一次客户端请求中返回最终答案，此时本地 tool_calls 可能仍为空。若必须保证查询指定数据源，应采用下一节的本地函数方案。

## 4. 方案 B：由你手写的 Agent 调用天气函数

适合学习 [Agent 循环](../../../docs/agent-loop.md)。下面用模拟观测值展示消息协议，没有连接真实天气服务。

```python
weather_tool = {
    "type": "function",                     # 本地执行的函数类型
    "function": {
        "name": "get_weather",              # 与本地工具注册名一致
        "description": "查询指定城市的当前实测气温和观测时间。",
        "parameters": {                     # JSON Schema 描述参数结构
            "type": "object",               # 函数参数是一个对象
            "properties": {                 # 可以接收哪些字段
                "city": {"type": "string", "description": "城市名"},
            },
            "required": ["city"],           # city 必须提供
            "additionalProperties": False,  # 不接收未声明的字段
        },
    },
}
first_request = {
    "model": "deepseek-flash",
    "messages": [{"role": "user", "content": "北京现在多少度？"}],
    "tools": [weather_tool],                # 只声明函数，不上传 Python 代码
    "thinking": {"type": "disabled"},       # 强制函数调用时关闭思考
    "tool_choice": {"type": "function", "function": {"name": "get_weather"}},
    "max_tokens": 512,
}
```

这里 first_request 是 HTTP 请求体示例，不能把 thinking 直接作为 OpenAI SDK 的标准关键字参数。真实运行时第一轮接收模型返回的 assistant 消息；下面手工模拟该消息与执行结果。

```python
import json

assistant = {
    "role": "assistant",                    # 模型提出请求
    "content": None,                        # 本轮没有自然语言答案
    "tool_calls": [{
        "id": "call_001",                   # 真实值由模型响应提供
        "type": "function",
        "function": {
            "name": "get_weather",
            "arguments": '{"city":"北京"}',  # 注意这里是 JSON 字符串
        },
    }],
}
call = assistant["tool_calls"][0]
args = json.loads(call["function"]["arguments"])
# 实际应校验函数白名单和所有参数，再调用获授权的天气服务。
tool_result = {
    "role": "tool",                          # 工具执行器写入结果
    "tool_call_id": call["id"],              # 同一次调用必须使用同一 ID
    "content": json.dumps({
        "city": args["city"], "temperature_c": 5,
        "observed_at": "2026-12-20T10:00:00+08:00", "source": "模拟数据",
    }, ensure_ascii=False),
}
second_request = {
    **first_request,                         # 沿用模型和工具描述
    "messages": [*first_request["messages"], assistant, tool_result],
    "tool_choice": "auto",                   # 允许返回最终回答
}
```

第一轮发用户问题，第二轮发「用户问题 + 模型调用请求 + 工具结果」。模型也可能再次请求工具。一次返回多个调用时，逐个关联结果；仅支持单调用的学习版应明确拒绝多调用。真实数据源不可用时，工具应报告失败，不能把模拟温度作为真实结果。

## 5. Chat Completions 请求参数速查

以下按[官方接口定义](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)整理。顶层必填项为 model 和 messages，其余参数按功能选用。nullable 表示允许显式传 null，required 表示键必须出现，两者可以同时成立。

| 字段 | 类型 | 意义、约束与常见错误 |
| --- | --- | --- |
| model | string | 必填。当前页面列出 deepseek-flash、deepseek-v4-pro。具体工具支持范围另看工具指南 |
| messages | array | 必填，按先后顺序组织当前有效上下文，角色规则见第 2 节 |
| thinking.type | string | 对象存在时 type 必填。enabled 或 disabled。显式模式优先于 reasoning_effort；两者都省略时默认思考 |
| reasoning_effort | string | none 关闭，low、high、max 指定思考强度，默认强度 high。兼容值 minimal 映射 low，medium 和 xhigh 映射 high |
| max_tokens | integer | 一次生成的 Token 上限，1 至 393216。非思考默认 8K，思考默认 64K，max 强度默认 128K。仍受上下文总容量限制 |
| response_format.type | string | text 或 json_object。选择 JSON 时也要在提示中要求 JSON，检查空白和截断，解析后仍需验证业务字段 |
| stop | string 或字符串数组 | 遇到指定序列停止生成。最多 16 个，每项非空且 UTF-8 不超过 512 字节。与响应的 finish_reason 区分 |
| stream | boolean | 默认 false。true 使用 SSE 增量返回，正常结束有 [DONE] 标记 |
| stream_options.include_usage | boolean | 仅配合 stream=true。当前文档规定末块携带总用量，启用后前面的块也有 usage 键，值为 null |
| temperature | number | 0 至 2，默认 1。较低更集中，思考时不生效。0 不保证事实正确 |
| top_p | number | 大于 0 且不超过 1。通常与温度二选一。Flash 非思考固定 1，思考时最低 0.95。V4 Pro 思考时启用工具为 0.95，否则为 1；非思考时可调 |
| tools | array | 允许使用的工具列表，名称须唯一，详细字段见下表 |
| tool_choice | string 或 object | 控制选择策略，不负责注册工具 |
| safety_check.level | string | low 为默认检查，high 开启额外输入输出审核 |
| title.enabled | boolean | true 请求返回简短会话标题 |
| logprobs | boolean | 默认 false。开启后返回生成 Token 的对数概率，不能当作答案真实性评分 |
| top_logprobs | integer | 0 至 20，配合 logprobs=true，指定各位置候选 Token 数 |

### tools 与 tool_choice

| 字段或取值 | 含义 |
| --- | --- |
| tools[].type | function 表示客户端函数，deepseek_web_search 用于服务端搜索，deepseek_read_url 用于阅读最后一条用户消息里的链接 |
| function.name | 必填，最长 128 个字符，使用英文字母、数字、下划线或连字符 |
| function.description | 说明用途、使用时机和限制，帮助模型选工具 |
| function.parameters | 输入 JSON Schema，省略表示无参数。properties 定义字段，required 指定必填字段 |
| function.strict | 默认 false。严格模式为 Beta，需按[工具调用指南](https://api-docs.deepseek.com/zh-cn/guides/function_calling/)指定端点和支持的 Schema 配置 |
| tool_choice="none" | 关闭全部工具。未声明工具时为默认行为 |
| tool_choice="auto" | 有工具时的默认值。允许直接回答或发起工具调用 |
| tool_choice="required" | 仅使用客户端函数时要求调用一个或多个。声明联网工具时按 auto 处理 |
| tool_choice.type 与 tool_choice.function.name | type 为 function，name 指定已声明的函数。不能指定强制执行内置联网工具 |

思考模式下不要强制 required 或指定函数，官方说明存在 400 限制。练习强制调用时使用非思考模式、只声明客户端函数。第二轮应允许结束，否则会反复请求工具。

## 6. 逐字段读懂你贴出的响应

下面用 Python 字典重排这次非流式响应。保留关键数值，省略请求标识和部分正文。SDK 序列化结果可能包含兼容字段，即使值为 None 也会显示。

```python
sample = {
    "id": "729a6494-…",                    # 整个响应的 ID，用于排查请求
    "object": "chat.completion",          # 对象种类
    "created": 1797770894,                # 创建时间，Unix 秒，不是天气观测时间
    "model": "deepseek-flash",            # 服务端报告的模型标识
    "system_fingerprint": "73542ed2c8053d571c85d712aa4ac397",  # 后端配置标识
    "metadata": None,                     # 附加元数据，本例无值
    "moderation": None,                   # SDK 审核信息槽位，空值不能说明是否审核
    "service_tier": None,                 # 服务层级信息，本例未提供
    "choices": [{                         # 候选结果数组
        "index": 0,                       # 第一个候选
        "finish_reason": "length",        # 生成到达长度限制
        "logprobs": None,                 # 未提供 Token 对数概率
        "message": {
            "role": "assistant",         # 模型生成的消息
            "content": "我无法实时获取北京的当前温度。…",  # 可见正文节选
            "refusal": None,              # 没有单独的拒绝说明
            "annotations": None,          # 本例无引用等注释
            "audio": None,                # SDK 音频兼容字段，本例未提供
            "function_call": None,        # 旧式单函数调用字段
            "tool_calls": None,           # 没有客户端待执行函数
        },
    }],
    "usage": {
        "completion_tokens": 32,          # 生成用量，正好达到本次上限
        "prompt_tokens": 8,               # 输入用量
        "total_tokens": 40,               # 输入加生成
        "completion_tokens_details": {
            "accepted_prediction_tokens": None,  # SDK 预测内容中被接受的数量
            "audio_tokens": None,                # 输出音频用量
            "reasoning_tokens": None,            # 本次未给出推理用量
            "rejected_prediction_tokens": None,  # SDK 预测内容中未被接受的数量
        },
        "prompt_tokens_details": {
            "audio_tokens": None,         # 输入音频用量
            "cache_write_tokens": None,   # 缓存写入用量，本次未提供
            "cached_tokens": 0,           # 输入中复用的 Token
            "text_tokens": None,          # 未单列文本用量
        },
        "prompt_cache_hit_tokens": 0,     # DeepSeek 统计的缓存命中输入
        "prompt_cache_miss_tokens": 8,    # 未命中的输入，不要再加进 total_tokens
    },
}
```

其他按功能出现的字段：

| 路径 | 注释 |
| --- | --- |
| choices[].message.reasoning_content | 思考相关内容，独立于最终正文 |
| choices[].message.title | 请求会话标题时的标题 |
| choices[].message.annotations | 引用等注释，使用搜索时结合正文核对来源 |
| choices[].message.server_tool_calls | 服务端工具调用记录 |
| choices[].logprobs.content / reasoning_content | 对应文本的 Token 概率条目。token 为文本，logprob 为对数概率，bytes 为字节序列，top_logprobs 为同位置备选项 |
| usage.completion_tokens_details.safety_tokens | 高等级审核产生的用量，已计入生成量 |
| usage.server_tool_use | tool_search 记录搜索次数，tool_fetch 记录网页抓取次数，tool_image_search 记录图片搜索次数。全零时可能省略 |
| choices[].delta | 流式增量，按顺序拼接正文和工具参数片段，不能把半段参数当完整 JSON |

## 7. 如何接到自己的 decide 方法

| finish_reason | 处理建议 |
| --- | --- |
| stop | 正常结束或命中停止序列。检查正文、拒绝信息和证据，非空最终正文可封装为 Answer |
| tool_calls | 读取 message.tool_calls，校验名称、调用 ID 和参数后封装为 Call，交给引擎 |
| length | 检查输出上限和输入预算，必要时有限重试。不要执行截断的参数 |
| content_filter | 内容过滤导致中止，向调用方报告状态 |
| insufficient_system_resource | 推理资源不足，按预算决定是否稍后重试 |
| aborted | 生成中止，保留诊断信息，检查取消或中断原因 |

在 [DeepSeekModel](deepseek.py) 中，调试打印可以用 response.model_dump_json()。最终 Answer.text 应取模型正文。下一轮应把相关历史转换成 messages，不能只取最后一条 tool 消息。max_tokens 控制一次生成的长度，[run](../engine.py) 的 max_steps 控制整个任务最多调用模型几次。

### 三道复习题

1. 打开思考，没提供工具，能保证获得当前气温吗？不能。思考无法凭空产生实时观测。
2. 内置搜索成功后，tool_calls 一定有值吗？不一定。查看服务端工具记录、引用和统计。
3. latest_reminder 适合放「请用中文回答」这种通用规则吗？通用规则应放 system，该扩展只承载规定格式的用户环境信息。
