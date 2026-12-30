import os

from openai import OpenAI, omit
from openai.types.chat.chat_completion import Choice

from agent_harness.config import ModelConfig, get_settings
from agent_harness.context.token_meter import create_token_meter
from agent_harness.contracts import Answer, Call, History, Message, Model
from agent_harness.harness.result import TokenUsage
from agent_harness.harness.usage import record_usage
from agent_harness.models.chat_messages import to_chat_messages
from agent_harness.tools.bootstrap import create_default_registry
from agent_harness.tools.registry import ToolRegistry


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

    def request_tools(self) -> list[dict[str, object]]:
        """工具计量与实际发送使用相同的定义，包含配置启用的服务端搜索。"""
        tools = [dict(schema) for schema in self.registry.schemas()]
        if self.config.web_search:
            tools.insert(0, {"type": "deepseek_web_search"})
        return tools

    def _request(self, history: History, *, max_tokens: int, text_only: bool) -> Choice:
        """对话和纯文本生成共用同一个客户端。调用方分别处理返回的候选消息。"""
        if not history:
            raise ValueError("历史消息不能为空")
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError("max_tokens 必须是正整数")

        messages = to_chat_messages(history)

        # 纯文本请求忽略对话中的工具、联网和思考开关，不修改共享配置或工具注册表。
        tools = [] if text_only else self.request_tools()
        thinking = not text_only and self.config.thinking

        # 固定工具开销已在 ContextManager.open 时统计。本处只展示实际发送的消息估值。
        if not text_only and self.meter is not None:
            message_tokens = self.meter.count_payload(messages)
            print(f"对话消息 Token 估算（不含工具定义）={message_tokens}")

        response = self.client.chat.completions.create(
            model=self.config.model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=self.config.temperature,
            stream=False,
            tool_choice="auto" if tools else omit,  # omit 让 SDK 从请求体中省略这个字段。
            extra_body={
                "thinking": {"type": "enabled" if thinking else "disabled"},
                **({"tools": tools} if tools else {}),
            },
        )
        if not response.choices:
            raise RuntimeError("DeepSeek 未返回候选回答")
        choice = response.choices[0]

        # 打印服务端返回的模型信息
        print("服务端返回模型：", response.model)
        print("响应 ID：", response.id)
        print("系统指纹：", response.system_fingerprint)
        print("结束原因：", choice.finish_reason)

        usage = response.usage
        record_usage(None if usage is None else TokenUsage(
            input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
        ))
        return choice

    def generate_text(self, messages: History, *, max_tokens: int) -> str:
        """只接受完整的纯文本。截断或出现工具调用时，由上层保留旧摘要。"""
        choice = self._request(messages, max_tokens=max_tokens, text_only=True)
        if choice.finish_reason != "stop":
            raise ValueError(f"纯文本生成未正常结束：{choice.finish_reason}")
        message = choice.message
        if message.tool_calls or message.function_call or getattr(message, "server_tool_calls", None):
            raise ValueError("纯文本请求意外返回工具调用")
        text = (message.content or "").strip()
        if not text:
            raise ValueError("模型返回正文为空")
        return text

    def decide(self, history: History) -> Call | Answer:
        """普通对话保留原始响应，方便下一次请求还原工具调用和扩展字段。"""
        choice = self._request(history, max_tokens=self.config.max_tokens, text_only=False)
        message = choice.message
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
