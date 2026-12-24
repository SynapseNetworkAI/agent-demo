"""增量摘要策略。对外统一由 ContextManager 调度，原始会话仍由 SessionManager 保管。"""

from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from typing import TYPE_CHECKING

from ...config import Settings
from ...contracts import History, Message
from ...session import Session
from ..token_meter import TokenMeter
from ..window import SlidingWindow, boundaries
from .compressor import ContextCompressor

if TYPE_CHECKING:
    from ...session.summary_store import MemorySummaryStore, SummaryStore


def background(text: str) -> Message:
    """将摘要包装为仅用于本次请求的历史背景，避免写回 Session 或提升为系统指令。"""
    return Message("user", "【历史摘要，仅作背景，以当前指令为准】\n" + text)


class SummaryStrategy:
    """通过组合复用 SlidingWindow.split，两种策略遵守同一份 build 约定。"""

    def __init__(self, meter: TokenMeter, compressor: ContextCompressor,
                 store: "SummaryStore | MemorySummaryStore", *, threshold_tokens: int,
                 retain_tokens: int, summary_cap: int, tool_tokens: int = 0) -> None:
        self.meter = meter
        self.window = SlidingWindow(meter)
        self.compressor = compressor
        self.store = store
        # 对话阈值包含工具定义。保留目标只约束近期已完成问答的原文。
        self.threshold_tokens = threshold_tokens
        self.tool_tokens = tool_tokens
        self.retain_tokens = retain_tokens
        # 独立的纯文本摘要请求有固定输出上限，不随触发比例变化。
        self.summary_cap = summary_cap

    @classmethod
    @contextmanager
    def open(cls, compressor: ContextCompressor, settings: Settings, *,
             tool_tokens: int) -> Iterator["SummaryStrategy"]:
        """策略与摘要器共用模型计量器，避免两处预算计算使用不同的词表。"""
        # 只有打开增量摘要策略才需要存储。单独调用摘要器无需依赖检查点模块。
        from ...session.sqllite.database import open_database
        from ...session.summary_store import MemorySummaryStore, SummaryStore

        # 关闭自动保存或使用内存会话时，摘要也只存在于本次任务中。
        durable = settings.session.storage == "sqlite" and settings.session.auto_save
        # 模型标识只用于隔离不同配置的检查点，切换模型时避免复用不兼容的摘要。
        policy = f"{settings.model.identity}:summary-v1"
        with ExitStack() as stack:
            if durable:
                db = stack.enter_context(closing(open_database(settings.session.database)))
                store = SummaryStore(db, policy)
            else:
                # 内存数据库每次连接都需要重新建表，临时摘要直接保存在字典中。
                store = MemorySummaryStore(policy)
            yield cls(compressor.meter, compressor, store,
                      threshold_tokens=settings.threshold_tokens, tool_tokens=tool_tokens,
                      retain_tokens=settings.retain_tokens, summary_cap=settings.context.summary_cap)

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History:
        """手写练习 C。选择一份包含摘要、近期原文与当前轮的请求快照。

        检查已有摘要的版本和覆盖位置，能复用时不再调用模型。超预算时只对
        尚未覆盖的完整历史问答调用 self.window.split。新摘要仅合并旧摘要
        和本次移出的原文，保留系统前缀与当前轮，最终计量通过后才保存。
        对话输入包含 self.tool_tokens，阈值为 self.threshold_tokens。
        self.summary_cap 限制摘要生成长度。失败时应保留旧检查点。
        """
        history = session.snapshot()
        checkpoint = self.store.load(session.session_id)
        if checkpoint is None:
            # 不存在检查点
            # 【1-15 】，5 是阈值 超过阈值需要压缩  1-10 older 需要压缩 11-15 recent 。
            # 1-10 增量压缩 在摘要中找之前的stop 8 这次压缩 【 历史1-8压缩 + 9 10 】
            # 查找压缩检查点
            older, recent = self.window.split(history, retain_tokens=self.retain_tokens)
            if older:
                # 压缩
                summarize_message=self.compressor.summarize(older,max_tokens=self.summary_cap)
                self.store.save(session.session_id, checkpoint, (), summarize_message.text)
        else:
            stop=checkpoint.stop
            # 存在检查点
            # 判断历史摘要 stop是否是最新stop
            summarize_message = Message("user", checkpoint.text)
            if stop != len(older):
                #增量压缩
                summarize_message = self.compressor.summarize((summarize_message,older[stop]), max_tokens=self.summary_cap)
                # 更新检查点
                self.store.save(session.session_id,checkpoint,older[:stop], summarize_message.text)

        return history
