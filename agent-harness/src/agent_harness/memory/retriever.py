from typing import Protocol


class MemoryRetriever(Protocol):
    """从指定作用域查找与当前任务相关的记忆。"""

    def retrieve(self, query: str, *, scope: str, limit: int) -> tuple[str, ...]:
        """按相关性返回至多 limit 条文本，无匹配时返回空元组。"""
        ...
