"""会话的内存实现，负责管理消息，持久化由 SessionStore 负责。"""

from uuid import uuid4

from ..contracts import Message
from .session import Session


class InMemorySession(Session):
    def __init__(self, session_id: str | None = None) -> None:
        # 新会话自动生成 ID，恢复会话时复用原来的 ID。
        self.session_id = str(uuid4()) if session_id is None else session_id
        self._messages: list[Message] = []

    def append(self, message: Message) -> None:
        self._messages.append(message)

    def snapshot(self, start: int = 0) -> tuple[Message, ...]:
        """默认返回完整快照；增量保存时只复制尚未写入的尾部。"""
        if start == 0:
            return tuple(self._messages)
        return tuple(self._messages[start:])

    def tool_result(self, call_id: str) -> Message | None:
        # 请求和结果共用 ID，只返回工具执行结果。
        for message in reversed(self._messages):
            if message.role == "tool" and message.call_id == call_id:
                return message
        return None
