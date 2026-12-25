"""会话的内存实现，负责管理消息，持久化由 SessionStore 负责。"""

from uuid import uuid4

from ..contracts import Message
from .session import Session


class InMemorySession(Session):
    """引擎运行时的消息列表。memory 和 sqlite 两种配置都用它来接收新消息。"""

    def __init__(self, session_id: str | None = None) -> None:
        # 新会话自动生成 ID。恢复已有会话时复用 sessions.session_id，修复任务沿用原会话。
        self.session_id = str(uuid4()) if session_id is None else session_id
        # 按追加顺序保存完整原文，列表下标对应 messages.position，跨轮次连续计数。
        self._messages: list[Message] = []

    @property
    def message_count(self) -> int:
        """打开会话时直接取长度，避免为记录本次起点而复制全部历史。"""
        return len(self._messages)

    def append(self, message: Message) -> None:
        # 列表下标就是本条消息在会话中的位置。保留追加顺序，保存时再写入 position。
        self._messages.append(message)

    def snapshot(self, start: int = 0) -> tuple[Message, ...]:
        """默认返回完整快照。传入已保存的消息数 start 时，只复制从该位置开始的消息。"""
        if start == 0:
            return tuple(self._messages)
        return tuple(self._messages[start:])

    def turn_messages(self, turn_id: str) -> tuple[Message, ...]:
        # 只筛选这一轮，保留原始顺序和完整会话。未知 ID 返回空元组。
        return tuple(message for message in self._messages if message.turn_id == turn_id)

    def tool_result(self, call_id: str) -> Message | None:
        # 请求和结果共用 ID，只返回工具执行结果。
        for message in reversed(self._messages):
            if message.role == "tool" and message.call_id == call_id:
                return message
        return None
