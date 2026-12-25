"""统一的配置入口，导入模块时不读取文件。"""
from functools import cache

from .loader import DEFAULT_CONFIG, load_settings
from .settings import AgentConfig, ContextConfig, ModelConfig, SessionConfig, Settings

__all__ = [
    "DEFAULT_CONFIG", "load_settings", "get_settings", "AgentConfig",
    "ContextConfig", "ModelConfig", "SessionConfig", "Settings",
]


@cache
def get_settings() -> Settings:
    """
    获取全局默认配置。

    第一次调用时读取 application.toml。
    后续调用直接返回缓存中的 Settings 对象。
    """
    return load_settings()
