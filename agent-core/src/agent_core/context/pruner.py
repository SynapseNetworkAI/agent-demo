from typing import Protocol

from ..contracts import Message


class ToolResultPruner(Protocol):
    """限制单条工具结果的体积，不改写原始会话。"""

    def prune(self, messages: tuple[Message, ...], *,
              max_chars_per_result: int) -> tuple[tuple[Message, ...], tuple[str, ...]]:
        """返回处理后的消息和被修剪的调用 ID，未修剪时 ID 元组为空。

        在正文中标明省略位置，保留首尾、调用 ID、名称、顺序及其他消息。
        调用方可凭 ID 回查同一会话的原始结果，字符预算包含省略标记。
        """
        ...
