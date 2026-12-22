"""增量摘要策略。对外统一由 ContextManager 调度，原始会话仍由 SessionManager 保管。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING

from ...config import Settings
from ...contracts import History, Message
from ...session import Session
from ..token_meter import TokenMeter
from ..window import SlidingWindow
from .compressor import ContextCompressor

if TYPE_CHECKING:
    from ...session.summary_store import SummaryStore


def background(text: str) -> Message:
    """将摘要包装为仅用于本次请求的历史背景，避免写回 Session 或提升为系统指令。"""
    raise NotImplementedError("练习 A：包装历史摘要消息")


def boundaries(history: History) -> tuple[int, int]:
    """返回系统前缀的结束位置和当前轮的起点，均按原始快照的下标计数。

    例如系统头在位置 0，已完成问答占位置 1～8，当前轮从 9 开始，预期为 (1, 9)。
    当前轮中的工具请求与结果必须完整保留。历史轮次可参考 session.store.validate_turn。
    """
    raise NotImplementedError("练习 A：识别消息范围和完整轮次边界")


class SummaryStrategy:
    """通过组合复用 SlidingWindow.split，两种策略遵守同一份 build 约定。"""

    def __init__(self, meter: TokenMeter, compressor: ContextCompressor,
                 store: "SummaryStore", *, summary_cap: int) -> None:
        self.meter = meter
        self.window = SlidingWindow(meter)
        self.compressor = compressor
        self.store = store
        self.summary_cap = summary_cap

    @classmethod
    @contextmanager
    def open(cls, compressor: ContextCompressor, settings: Settings) -> Iterator["SummaryStrategy"]:
        """策略与摘要器共用模型计量器，避免两处预算计算使用不同的词表。"""
        # 只有打开增量摘要策略才需要存储。单独调用摘要器无需依赖检查点模块。
        from ...session.summary_store import SummaryStore

        # 关闭自动保存或使用内存会话时，摘要也只存在于本次任务中。
        durable = settings.session.storage == "sqlite" and settings.session.auto_save
        database = settings.session.database if durable else ":memory:"
        # 模型标识只用于隔离不同配置的检查点，切换模型时避免复用不兼容的摘要。
        policy = f"{settings.model.identity}:summary-v1"
        with closing(sqlite3.connect(database)) as db:
            store = SummaryStore(db, policy, check_saved=durable)
            yield cls(compressor.meter, compressor, store, summary_cap=settings.context.summary_cap)

    def build(self, session: Session, *, token_budget: int,
              memories: tuple[str, ...] = ()) -> History:
        """手写练习 C。选择一份包含摘要、近期原文与当前轮的请求快照。

        检查已有摘要的版本和覆盖位置，能复用时不再调用模型。超预算时只对
        尚未覆盖的完整历史问答调用 self.window.split。新摘要仅合并旧摘要
        和本次移出的原文，保留系统前缀与当前轮，最终计量通过后才保存。
        summary_cap 属于 token_budget 内的预留，失败时应保留旧检查点。
        """
        raise NotImplementedError("练习 C：请手写 SummaryStrategy.build")
