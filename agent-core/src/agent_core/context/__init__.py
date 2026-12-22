"""上下文管理的公开入口，调用方无需导入具体策略。"""

from .manager import ContextManager

__all__ = ["ContextManager"]
