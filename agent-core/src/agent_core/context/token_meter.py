from typing import Protocol

from ..contracts import Message


class TokenMeter(Protocol):
    """估算模型输入占用，具体计量方式取决于模型。"""

    def count(self, messages: tuple[Message, ...]) -> int:
        """估算消息及其格式开销，不含外部工具定义和预留输出。"""
        ...
