"""将本地会话快照转换成 Chat Completions 消息，供请求和历史计量共用。"""

import json
from typing import TYPE_CHECKING

from agent_harness.contracts import Message

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionMessageParam


def to_chat_messages(history: tuple[Message, ...]) -> list["ChatCompletionMessageParam"]:
    messages: list["ChatCompletionMessageParam"] = []
    for msg in history:
        if msg.role == "user":
            messages.append({"role": "user", "content": msg.text})
        elif msg.role == "system":
            messages.append({"role": "system", "content": msg.text})
        elif msg.role == "assistant":
            if msg.raw_message:
                # 原始助手消息包含工具调用和供应商扩展字段，避免再加一次 msg.text。
                messages.append(json.loads(msg.raw_message))
            elif msg.call_id:
                raise ValueError("缺少原始工具调用消息")
            else:
                messages.append({"role": "assistant", "content": msg.text})
        else:
            if not msg.call_id:
                raise ValueError("工具结果缺少调用 ID")
            messages.append({"role": "tool", "tool_call_id": msg.call_id, "content": msg.text})
    return messages
