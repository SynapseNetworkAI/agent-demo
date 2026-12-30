"""只做能力分发。各应用在启动时把受信配置解析为客户端或工厂。"""

from collections.abc import Callable, Mapping

from .contracts import AgentClient, TextModel


class ProfileError(ValueError):
    """配置缺失或该执行配置不具备所请求的能力。"""


class HarnessRegistry:
    """按用途显式注册。注册工厂避免在多个任务之间共享带会话状态的实例。"""

    def __init__(self, *, text: Mapping[str, Callable[[], TextModel]],
                 agents: Mapping[str, Callable[[], AgentClient]]) -> None:
        self._text = dict(text)
        self._agents = dict(agents)

    def text(self, profile: str) -> TextModel:
        """固定问答只允许选择文本模型，不能隐式启动带 Shell 工具的 Agent。"""
        factory = self._text.get(profile)
        if factory is None:
            raise ProfileError(f"未注册文本生成配置 {profile}")
        return factory()

    def agent(self, profile: str) -> AgentClient:
        """Agent 的读写权限与工作区由装配层绑定，不能借由问题文本覆盖。"""
        factory = self._agents.get(profile)
        if factory is None:
            raise ProfileError(f"未注册会话执行配置 {profile}")
        return factory()
