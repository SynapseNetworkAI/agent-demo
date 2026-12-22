"""上下文管理的统一入口。策略在一次任务开始时选定，循环中只调用 build。"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol

from ..config import Settings
from ..contracts import History, Model
from ..session import Session
from .token_meter import TokenMeter


class ContextStrategy(Protocol):
    """内部策略只负责选择本轮输入，不修改 Session 里的原始消息。"""

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> History: ...


class ContextManager:
    """引擎只认识这个入口。直接传入计量器时沿用默认滑动窗口。"""

    def __init__(self, meter: TokenMeter | None, *,
                 strategy: ContextStrategy | None = None) -> None:
        if strategy is None and meter is not None:
            from .window import SlidingWindow

            strategy = SlidingWindow(meter)
        self._strategy = strategy

    @classmethod
    @contextmanager
    def open(cls, model: Model, settings: Settings) -> Iterator["ContextManager"]:
        """按本次配置装配策略，复用模型的计量器，退出时释放摘要存储连接。"""
        # 模型工厂已经选好了适配器。这里只读取协议提供的能力，不判断供应商。
        if settings.context.strategy == "sliding_window":
            # 沿用旧配置的行为。没有计量器时返回全量快照，窗口模式无需摘要器。
            yield cls(model.meter)
            return

        from .summary import ContextCompressor, SummaryStrategy

        # 每次任务只创建一个摘要器。它会检查计量器，并复用对话模型做纯文本生成。
        compressor = ContextCompressor(model, input_budget=settings.context.summary_input_budget)
        with SummaryStrategy.open(compressor, settings) as strategy:
            yield cls(compressor.meter, strategy=strategy)

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> History:
        """返回本次 model.decide 的消息快照，token_budget 约束整份消息。"""
        if type(token_budget) is not int or token_budget <= 0:
            raise ValueError("token_budget 必须是正整数")
        if self._strategy is None:
            return session.snapshot()
        return self._strategy.build(session, token_budget=token_budget, memories=memories)
