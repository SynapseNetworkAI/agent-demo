from typing import Protocol

from ..contracts import Message


class Session(Protocol):
    """管理一次会话的原始消息，和模型本轮可见的上下文分开。"""

    session_id: str  # 持久化与恢复时用于标识同一会话。

    def append(self, message: Message) -> None:
        """按发生顺序追加一条消息，保留工具调用 ID。"""
        ...

    def snapshot(self) -> tuple[Message, ...]:
        """返回当前完整消息快照，后续追加不影响已有快照。"""
        ...

    def tool_result(self, call_id: str) -> Message | None:
        """按会话内唯一的调用 ID 查找未修剪结果，找不到时返回 None。"""
        ...
