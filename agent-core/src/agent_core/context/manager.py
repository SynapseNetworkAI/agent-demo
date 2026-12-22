from typing import Protocol

from ..contracts import Message
from ..session import Session
from .token_meter import TokenMeter
from .window import SlidingWindow

class ContextManager:
    """从会话快照构建本轮模型输入，协调计量、修剪、窗口切分和摘要。"""

    def __init__(self, meter: TokenMeter):
        self.meter = meter
        self.window = SlidingWindow(meter)

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> tuple[Message, ...]:
        """返回可交给 Model.decide 的消息快照。

        token_budget 是扣除工具定义、输出预留等外部开销后的消息预算。
        召回的记忆也占用该预算。无法安全容纳必要消息时应明确报错。
        """
        history=session.snapshot()
        budget=self.meter.count(history)
        # 大于限制 裁剪
        if budget>token_budget:
            # 滑动窗口

            older,recent=self.window.split(history, retain_tokens=token_budget)
            return recent
        else:
            return history
