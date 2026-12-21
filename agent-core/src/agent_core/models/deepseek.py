import json
import os

from openai import OpenAI
from openai.types.chat import ChatCompletionMessageParam

from agent_core.config import ModelConfig, load_settings
from agent_core.contracts import Model, Message, Answer, Call
from agent_core.tools.bootstrap import create_default_registry
from agent_core.tools.registry import ToolRegistry


class DeepSeekModel(Model):
    """负责 DeepSeek 请求和消息转换，工具执行由引擎完成。"""

    def __init__(self, config: ModelConfig | None = None,
                 registry: ToolRegistry | None = None) -> None:
        # 直接运行本文件也使用统一配置。由工厂构建时无需再次读文件。
        self.config = config if config is not None else load_settings().model
        if self.config.provider != "deepseek":
            raise ValueError("当前配置未选择 DeepSeek，请通过 engine 启动")
        self.registry = registry if registry is not None else create_default_registry()
        api_key = os.getenv(self.config.api_key_env)
        if not api_key:
            raise ValueError(f"请先设置环境变量 {self.config.api_key_env}")
        self.client = OpenAI(api_key=api_key, base_url=self.config.base_url,
                             timeout=self.config.timeout, max_retries=self.config.max_retries)

    def decide(self, history: tuple[Message, ...]) -> Call | Answer:
        if not history:
            raise ValueError("历史消息不能为空")

        # 第二轮必须同时回传助手的工具请求和对应的执行结果。
        messages: list[ChatCompletionMessageParam] = []
        for msg in history:
            if msg.role == "user":
                messages.append({"role": "user", "content": msg.text})
            elif msg.role == "system":
                messages.append({"role": "system", "content": msg.text})
            elif msg.role == "assistant":
                if msg.raw_message:
                    messages.append(json.loads(msg.raw_message))
                elif msg.call_id:
                    raise ValueError("缺少原始工具调用消息")
                else:
                    messages.append({"role": "assistant", "content": msg.text})
            else:
                if not msg.call_id:
                    raise ValueError("工具结果缺少调用 ID")
                messages.append({"role": "tool", "tool_call_id": msg.call_id,
                                 "content": msg.text})

        # 每轮只读取已注册的工具描述，不重新创建注册表。
        tools = list(self.registry.schemas())
        if self.config.web_search:
            tools.insert(0, {"type": "deepseek_web_search"})
        print("messages=======")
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
        print("messages========",messages,response.model_dump_json(indent=2))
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