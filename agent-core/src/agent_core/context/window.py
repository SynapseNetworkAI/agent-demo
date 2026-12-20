from typing import Protocol

from ..contracts import Message


class SlidingWindow(Protocol):
    """为可压缩的历史选取近期原文，固定指令由上下文管理器单独保留。"""

    def split(self, history: tuple[Message, ...], *,
              retain_tokens: int) -> tuple[tuple[Message, ...], tuple[Message, ...]]:
        """依次返回早期和近期消息。切分不可拆开工具请求与对应结果。"""
        ...
