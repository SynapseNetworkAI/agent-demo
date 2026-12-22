from agent_core.contracts import Message
from agent_core.session import Session


class ContextManager:
    """从会话快照构建本轮模型输入，协调计量、修剪、窗口切分和摘要。"""

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> tuple[Message, ...]:
        # 通过 session.snapshot() 获取完整历史，不需要知道历史来自哪里。
        # 在这里手写窗口选择与压缩策略，保留原始会话供后续轮次使用。
        raise NotImplementedError("请在 ContextManager.build 中实现上下文选择")
