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

from ...session.summary_store import MemorySummaryStore, SummaryStore, fingerprint, SummaryConflict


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
        # 组装最新请求 摘要+剩余消息 判断是否超限 需要压缩
        # 获取系统消息结束位置和当前轮开始位置
        first, current_start = boundaries(history)
        # 系统消息
        system: History = history[:first]
        # 当前正在执行的整轮消息
        current: History = history[current_start:]
        # 没有历史摘要时，从系统消息之后开始
        stop = checkpoint.stop if checkpoint else first
        # 复用前验证检查点，即使本次输入很短也要检查。
        if checkpoint:
            if not (first < stop <= current_start):
                raise SummaryConflict(
                    f"检查点越界，first={first}，"
                    f"stop={stop}，current_start={current_start}"
                )
            if  fingerprint(history[:stop])!=checkpoint.digest:
                raise SummaryConflict("检查点被修改")
            # 检查是否切断了一轮完整的问答
            if history[stop].role != "user":
                raise SummaryConflict("摘要检查点未处于完整轮次边界")

        # stop 必须越过系统前缀、至多到当前轮起点，并指向一轮的 user 消息。
        # 先检查范围，再核对原始前缀（含系统消息）的 fingerprint 与 checkpoint.digest。
        # 位置或指纹失效时报告 SummaryConflict，避免跳过尚未摘要的原文。
        pending: History = history[stop:current_start]
        # 最后的消息是 input_messages = system + previous + pending + current
        previous_summarize: History = (background(checkpoint.text),) if checkpoint else ()
        input_messages: History = system + previous_summarize + pending + current
        new_stop = stop
        # 每次 build 都从 None 开始，只有本次生成了新摘要才需要保存。
        new_summary_text: str | None = None

        # 首次计量包含工具定义。低于阈值时直接复用，避免对同一份输入分词两次。
        if self.meter.count(input_messages) + self.tool_tokens < self.threshold_tokens:
            return input_messages

        required_tokens = (
                self.meter.count(system + current)
                + self.tool_tokens
        )
        # 切分前检查系统消息、当前整轮和工具定义的合计开销。
        if required_tokens > self.threshold_tokens:
            raise ValueError("当前请求超限", required_tokens, self.threshold_tokens)

        # 如果这些必留内容已经超过阈值，明确报错，避免白做一次历史摘要。
        # 自测：当前轮本身超限且有旧问答时，摘要模型的调用次数仍应为 0。
        # 需要压缩
        older, recent = self.window.split(pending, retain_tokens=self.retain_tokens)

        if older:
            # 增量压缩
            # 压缩前的材料大小
            before_tokens = self.meter.count(previous_summarize + older)
            summarize = self.compressor.summarize(previous_summarize + older, max_tokens=self.summary_cap)
            # 压缩后的摘要大小，包含背景标签
            after_tokens = self.meter.count((background(summarize.text),))
            if after_tokens >= before_tokens:
                raise ValueError("压缩后比之前还大", before_tokens, after_tokens)
            # 算进去，确认替换后的消息比“旧摘要 + 本次移出的原文”更短。
            # 如果没有缩短，停止本次压缩，保留旧检查点。
            input_messages = (
                    system
                    + (background(summarize.text),)
                    + recent
                    + current
            )
            new_stop = stop + len(older)
            # 只保存正文。background 的标签只用于请求，避免下次加载时重复添加。
            new_summary_text = summarize.text

        # 压缩后判断是否符合需求
        # TODO 6：区分“触发压缩”和“允许发送”。达到阈值就检查，最终输入等于阈值仍可发送。
        # older 为空时也要检查。以 8,000 为例，8,000 可返回，8,001 应报告实际用量和上限。
        # 此处没有正在处理的异常，裸 raise 会触发 RuntimeError。超限时应明确抛出 ValueError。
        if self.meter.count(input_messages) + self.tool_tokens > self.threshold_tokens:
            raise ValueError("超过阈值", self.threshold_tokens)
        # 对应第 5 步，最终计量通过且覆盖位置前进后，只提交新摘要的纯正文。
        # 保留原始前缀和读取到的旧检查点，让存储层核对版本，冲突时不要覆盖其他写入。
        if new_stop > stop and new_summary_text is not None:
            self.store.save(session.session_id, checkpoint, history[:new_stop], new_summary_text)
        return input_messages
