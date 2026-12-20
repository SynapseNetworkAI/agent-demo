from typing import Protocol

from ..contracts import Message


class ContextCompressor(Protocol):
    """只对选定的早期历史生成摘要。"""

    def summarize(self, older: tuple[Message, ...], *, max_tokens: int) -> Message:
        """在摘要预算内保留目标、约束、关键结论和未完成事项。"""
        ...
