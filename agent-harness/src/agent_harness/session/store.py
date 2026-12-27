"""按一次完整问答保存消息。会话恢复和轮次校验不依赖 SQLite。"""

from collections.abc import Iterable
from typing import Protocol

from ..contracts import Message
from .in_memory import InMemorySession
from .session import Session


class SessionStore(Protocol):
    """引擎按轮提交。手工构造的完整会话仍可显式保存。"""

    def save_turn(self, session_id: str, turn_id: str, messages: tuple[Message, ...],
                  *, expected_position: int | None = None) -> None:
        """提交一轮。expected_position 是生成回答时所依据的历史长度。"""
        ...

    def save(self, session: Session) -> None:
        """核对并保存手工构造的完整快照，包括没有 turn_id 的会话级消息。"""
        ...

    def load(self, session_id: str) -> Session | None:
        """恢复指定会话，未找到时返回 None。"""
        ...


def restore_session(session_id: str, messages: Iterable[Message]) -> InMemorySession:
    """顺序恢复原消息和轮次 ID，无需在连接上缓存会话对象或保存进度。"""
    session = InMemorySession(session_id)
    for message in messages:
        session.append(message)
    return session


def validate_turn(turn_id: str, messages: tuple[Message, ...]) -> None:
    """当前串行引擎的一轮包含一个问题、零到多组工具请求和结果、一个最终回答。"""
    if not turn_id or not turn_id.strip() or any(m.turn_id != turn_id for m in messages):
        raise ValueError("一轮消息必须共用同一个非空 turn_id")
    if len(messages) < 2 or messages[0].role != "user" or messages[0].call_id is not None:
        raise ValueError("完整轮次必须以用户提问开始")
    if messages[-1].role != "assistant" or messages[-1].call_id is not None:
        raise ValueError("完整轮次必须以助手的最终回答结束")

    # 只允许成对的本地工具调用。孤立的请求或结果都不能当作成功问答入库。
    if len(messages) % 2:
        raise ValueError("工具请求和结果必须成对出现")
    seen: set[str] = set()
    for i in range(1, len(messages) - 1, 2):
        request, result = messages[i], messages[i + 1]
        if (request.role != "assistant" or result.role != "tool"
                or not request.call_id or not request.call_id.strip() or request.call_id in seen
                or request.call_id != result.call_id or request.tool_name != result.tool_name):
            raise ValueError("工具请求和结果不匹配或 call_id 重复")
        seen.add(request.call_id)
