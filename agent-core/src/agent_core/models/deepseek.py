import json
from openai.types.chat import ChatCompletionMessageParam
from agent_core.contracts import Model, Message, Answer, Call
from agent_core.tools.bootstrap import create_default_registry

# 从环境变量读取密钥，避免在源码中保存凭据。
import os
from openai import OpenAI

client = OpenAI(
    api_key=os.environ["DEEPSEEK_API_KEY"],
    base_url="https://api.deepseek.com",
    timeout=60.0,
)

class DeepSeekModel(Model):
    """支持工具结果回传的适配器，联网搜索由 DeepSeek 服务端执行。"""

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

        registry = create_default_registry()

        # 组装所有提供给大模型的工具
        tools = [
            # DeepSeek 内置联网搜索工具
            {"type": "deepseek_web_search"},

            # 展开本地注册的所有工具描述
            *registry.schemas()
        ]

        response = client.chat.completions.create(
            model="deepseek-flash",
            messages=messages,
            max_tokens=1024,  # 给正文和来源留出空间，避免原来的 32 个 Token 截断回答。
            temperature=0,
            stream=False,
            tool_choice="auto",  # 模型自行判断是否搜索，声明工具不保证实际调用。
            extra_body={
                # 关闭思考仍可联网。通过 SDK 扩展字段传入 DeepSeek 专用工具。
                "thinking": {"type": "enabled"},
                "tools": tools,
            },
        )

        # 保留服务端扩展字段。普通 tool_calls 只表示需要客户端执行的调用。
        choices = response.choices
        print(response.model_dump_json(indent=2))
        if not choices:
            raise RuntimeError("DeepSeek 未返回候选回答")
        choice = choices[0]
        message=choice.message
        # 1. 模型直接回答
        if choice.finish_reason == "stop":
            if not message.content:
                raise ValueError("模型返回正文为空")
            return Answer(message.content)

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