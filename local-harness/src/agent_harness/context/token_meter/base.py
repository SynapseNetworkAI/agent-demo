import json
from abc import abstractmethod
from typing import Protocol

from agent_harness.contracts import Message
from agent_harness.models.chat_messages import to_chat_messages


class TokenMeter(Protocol):
    """估算模型输入占用，具体计量方式取决于模型。"""

    def count(self, messages: tuple[Message, ...]) -> int:
        """估算消息及其格式开销，不含外部工具定义和预留输出。"""
        ...

    def count_payload(self, payload: object) -> int:
        """估算已经组装好的消息列表或工具定义。"""
        ...

    @abstractmethod
    def text_tokens(self, text: str) -> int:
        """用当前模型的分词器计算一段文本。"""
        ...


class ChatTokenMeter(TokenMeter):
    """共用聊天消息的转换与序列化逻辑，子类只需实现文本分词。"""

    def count(self, messages: tuple[Message, ...]) -> int:
        # 上下文管理器还没组装请求时，可以直接传入会话快照。
        return self.count_payload(to_chat_messages(messages))

    def count_payload(self, payload: object) -> int:
        # 模型适配器已经组装好消息和工具，直接使用，避免重复转换历史。
        if not payload:
            return 0
        # 紧凑 JSON 近似消息的结构开销。实际输入量以服务端 usage 为准。
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self.text_tokens(text)
