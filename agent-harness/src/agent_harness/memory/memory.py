from typing import Protocol


class Memory(Protocol):
    """管理跨会话复用的知识，按作用域隔离不同用户或项目。"""

    def remember(self, text: str, *, scope: str, source_session_id: str) -> str:
        """记录可长期保留的内容及来源，返回记忆 ID。"""
        ...

    def forget(self, memory_id: str, *, scope: str) -> None:
        """按作用域和记忆 ID 移除对应记录。"""
        ...
