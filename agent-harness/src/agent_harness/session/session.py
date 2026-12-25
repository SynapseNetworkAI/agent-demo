from typing import Protocol

from ..contracts import Message


class Session(Protocol):
    """管理一次会话的原始消息，和模型本轮可见的上下文分开。"""

    session_id: str  # 对应 sessions 的主键。同一会话下的多个 turn_id 共用这一个编号。

    @property
    def message_count(self) -> int:
        """当前会话的消息总数，也是下一条消息的位置。"""
        ...

    def append(self, message: Message) -> None:
        """按发生顺序追加一条消息。工具请求和结果共用 call_id，普通问答无需该字段。"""
        ...

    def snapshot(self, start: int = 0) -> tuple[Message, ...]:
        """返回从 start 开始的消息快照，默认包含完整历史。"""
        ...

    def turn_messages(self, turn_id: str) -> tuple[Message, ...]:
        """按追加顺序取出一次提问的所有消息，包含工具请求、结果和最终回答。"""
        ...

    def tool_result(self, call_id: str) -> Message | None:
        """按会话内唯一的调用 ID 查找未修剪结果，找不到时返回 None。"""
        ...
