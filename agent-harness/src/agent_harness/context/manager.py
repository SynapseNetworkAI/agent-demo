"""任务开始时确定输入阈值和策略，循环中只传入不断变化的会话。"""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Protocol

from ..config import Settings
from ..contracts import History, Model
from ..session import Session
from .token_meter import TokenMeter


class ContextStrategy(Protocol):
    """策略在构造时取得固定预算。build 只选择本次请求的消息，不修改原始会话。"""

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History: ...


class ContextManager:
    """引擎只依赖 build。用 open 按配置装配，也可在测试中直接指定阈值。"""

    def __init__(self, meter: TokenMeter | None, *, threshold_tokens: int,
                 retain_tokens: int, tool_tokens: int = 0,
                 strategy: ContextStrategy | None = None) -> None:
        if type(threshold_tokens) is not int or threshold_tokens <= 0:
            raise ValueError("threshold_tokens 必须是正整数")
        if type(retain_tokens) is not int or not 0 <= retain_tokens < threshold_tokens:
            raise ValueError("retain_tokens 必须是非负整数且小于输入阈值")
        if type(tool_tokens) is not int or not 0 <= tool_tokens < threshold_tokens:
            raise ValueError("工具定义估值必须是非负整数且小于输入阈值")

        self.threshold_tokens = threshold_tokens
        self.retain_tokens = retain_tokens
        self.tool_tokens = tool_tokens
        if strategy is None and meter is not None:
            from .window import SlidingWindow

            strategy = SlidingWindow(meter, threshold_tokens=threshold_tokens,
                                     retain_tokens=retain_tokens, tool_tokens=tool_tokens)
        self._strategy = strategy

    @classmethod
    @contextmanager
    def open(cls, model: Model, settings: Settings) -> Iterator["ContextManager"]:
        """一个任务只选择一次策略，复用同一个模型和计量器。"""
        meter = model.meter
        # 工具定义在本次任务期间固定。执行工具后新增的请求与结果由消息计量器统计。
        tool_tokens = meter.count_payload(model.request_tools()) if meter is not None else 0

        with ExitStack() as stack:
            strategy = None
            if settings.context.strategy == "summary":
                from .summary import ContextCompressor, SummaryStrategy

                # 摘要是独立的无工具请求，固定输出上限只从它自己的窗口中扣除。
                compressor = ContextCompressor(
                    model, input_budget=settings.summary_input_budget,
                    summary_cap=settings.context.summary_cap,
                )
                strategy = stack.enter_context(
                    SummaryStrategy.open(compressor, settings, tool_tokens=tool_tokens)
                )

            yield cls(meter, threshold_tokens=settings.threshold_tokens,
                      retain_tokens=settings.retain_tokens, tool_tokens=tool_tokens,
                      strategy=strategy)

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History:
        """每次决策前读取最新消息。未配置计量器时沿用完整快照。"""
        if self._strategy is None:
            return session.snapshot()
        result = self._strategy.build(session, memories=memories)
        if result is None:
            raise NotImplementedError(f"请先完成 {type(self._strategy).__name__}.build()")
        return result
