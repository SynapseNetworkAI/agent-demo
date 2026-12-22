import os

from openai import OpenAI

from agent_core.config import ModelConfig, get_settings
from agent_core.context.token_meter import create_token_meter
from agent_core.contracts import Model, Message, Answer, Call
from agent_core.models.chat_messages import to_chat_messages
from agent_core.tools.bootstrap import create_default_registry
from agent_core.tools.registry import ToolRegistry


class DeepSeekModel(Model):
    """负责 DeepSeek 请求和消息转换，工具执行由引擎完成。"""

    def __init__(self, config: ModelConfig | None = None,
                 registry: ToolRegistry | None = None) -> None:
        # 直接运行本文件也使用统一配置。由工厂构建时无需再次读文件。
        self.config = config if config is not None else get_settings().model
        if self.config.provider != "deepseek":
            raise ValueError("当前配置未选择 DeepSeek，请通过 engine 启动")
        self.registry = registry if registry is not None else create_default_registry()
        api_key = os.getenv(self.config.api_key_env)
        if not api_key:
            raise ValueError(f"请先设置环境变量 {self.config.api_key_env}")
        # 每个模型实例只创建一次计量器。兼容没有配置本地分词器的旧 TOML。
        self.meter = create_token_meter(self.config) if self.config.tokenizer_path is not None else None
        self.client = OpenAI(api_key=api_key, base_url=self.config.base_url,
                             timeout=self.config.timeout, max_retries=self.config.max_retries)

    def decide(self, history: tuple[Message, ...]) -> Call | Answer:
        if not history:
            raise ValueError("历史消息不能为空")

        # 第二轮必须同时回传助手的工具请求和对应的执行结果。
        messages = to_chat_messages(history)

        # 每轮只读取已注册的工具描述，不重新创建注册表。
        tools = list(self.registry.schemas())
        if self.config.web_search:
            tools.insert(0, {"type": "deepseek_web_search"})
        # 直接计量本轮将要发给 SDK 的数据，包括配置开启的服务端搜索工具。
        if self.meter is not None:
            message_tokens = self.meter.count_payload(messages)
            tool_tokens = self.meter.count_payload(tools)
            print(f"输入 Token 估算  消息={message_tokens}  工具={tool_tokens}  "
                  f"合计={message_tokens + tool_tokens}")

        response = self.client.chat.completions.create(
            model=self.config.model,
            messages=messages,
            max_tokens=self.config.max_tokens,
            temperature=self.config.temperature,
            stream=False,
            tool_choice="auto",  # 模型自行判断是否搜索，声明工具不保证实际调用。
            extra_body={
                # 关闭思考仍可联网。通过 SDK 扩展字段传入 DeepSeek 专用工具。
                "thinking": {"type": "enabled" if self.config.thinking else "disabled"},
                **({"tools": tools} if tools else {}),
            },
        )
        # 打印服务端返回的模型信息
        print("服务端返回模型：", response.model)
        print("响应 ID：", response.id)
        print("系统指纹：", response.system_fingerprint)
        print("结束原因：", response.choices[0].finish_reason)

        if response.usage is not None:
            print(f"实际输入 Token={response.usage.prompt_tokens}")
        # 保留服务端扩展字段。普通 tool_calls 只表示需要客户端执行的调用。
        choices = response.choices
        if not choices:
            raise RuntimeError("DeepSeek 未返回候选回答")
        choice = choices[0]
        message=choice.message
        # 1. 模型直接回答
        if choice.finish_reason == "stop":
            if not message.content:
                raise ValueError("模型返回正文为空")
            return Answer(message.content, raw_message=message.model_dump_json(exclude_none=True))

        # 2. 模型要求执行本地工具
        if choice.finish_reason == "tool_calls":
            if not message.tool_calls:
                raise ValueError("模型没有返回工具调用信息")

            if len(message.tool_calls) != 1:
                raise ValueError("暂时只支持单个工具调用")
            # 获取模型请求调用的工具
            tool_call = message.tool_calls[0]
            if tool_call.type != "function":
                raise ValueError("不支持的工具类型")
            # 转换成我们自己定义的 Call 对象
            return Call(
                call_id=tool_call.id,
                name=tool_call.function.name,
                arguments_json=tool_call.function.arguments,
                raw_message=message.model_dump_json(exclude_none=True),
            )

        raise RuntimeError(
            f"模型异常结束：{choice.finish_reason}"
        )


if __name__ == "__main__":
    from datetime import datetime
    from zoneinfo import ZoneInfo

    # 用北京时间限定查询时点，避免把日预报当成当前实况。
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    question = ("磁盘剩余空间多少")
    print(question)
    decision = DeepSeekModel().decide(
        (Message("user", "我的电脑磁盘剩余空间是多少？"),)
    )
    if isinstance(decision, Call):
        print("调用ID：", decision.call_id)
        print("工具名称：", decision.name)
        print("调用参数：", decision.arguments_json)

    elif isinstance(decision, Answer):
        print("最终回答：", decision.text)
