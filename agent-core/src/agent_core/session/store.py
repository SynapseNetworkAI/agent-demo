from typing import Protocol

from .session import Session


class SessionStore(Protocol):
    """持久化同一会话的历史，不限定文件或数据库后端。"""

    def save(self, session: Session) -> None:
        """按会话 ID 保存当前状态，重复保存不应重复追加消息。"""
        ...

    def load(self, session_id: str) -> Session | None:
        """恢复指定会话，未找到时返回 None。"""
        ...
