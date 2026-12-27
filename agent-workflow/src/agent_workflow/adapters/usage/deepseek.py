"""DeepSeek Harness 计量入口。事件只在适配器内解析，不保存正文、工具参数或密钥。"""

from collections.abc import Mapping
from dataclasses import dataclass

from ...metering import UsageBatch


@dataclass(frozen=True, slots=True, kw_only=True)
class TimedEvent:
    """采集时保留调用时刻。不能用稍后重放整份历史的时间覆盖原时间。"""

    at_ms: int                     # 原始事件发生时间，Unix 毫秒。
    payload: Mapping[str, object]  # SDK 的单个事件。只读取白名单字段。


@dataclass(frozen=True, slots=True, kw_only=True)
class DeepSeekTurn:
    """限定一次业务输入的事件范围。多模型或子会话需要逐条确认归属后再合并。"""

    session_id: str                # 真实 SDK 会话编号，不能拿 Workflow 的 session_id 代替。
    provider: str                  # 该组事件的计费路由。
    model: str                     # 已核实该组事件由同一模型产生。
    events: tuple[TimedEvent, ...]  # 调用方先按本次输入切分，禁止传入整个多轮会话。
    complete: bool                 # 是否核实该尝试事件范围完整。仅收到结束信号未必足够。


class DeepSeekUsageAdapter:
    """13.2 练习。按结构实现 UsageAdapter[DeepSeekTurn]，无需继承 SDK 客户端。"""

    def extract(self, source: DeepSeekTurn, *, invocation_id: str) -> UsageBatch:
        """逐次提取 assistant/message，返回 CALL 批次。此处不定价、不写数据库。

        仅对 data.message.id 对应的最终模型消息取 data.usage。按 session_id:消息号
        生成稳定来源编号，跳过流式片段、工具响应和整轮汇总。完全相同的重复通知合并，
        编号相同用量不同抛 UsageConflict。缺少可追溯编号时不编造随机编号。
        SDK 的 inputTokens 已是未缓存输入。cacheReadTokens 和 cacheWriteTokens
        在明确省略零值的事件格式下可补 0。总数缺失时由完整分项恢复，矛盾时拒绝。
        消息缺 usage 仍计入应有条数。缺少编号、流中断或空流时范围未知，用 None。
        """
        raise NotImplementedError("13.2 从 DeepSeek SDK 的最终消息提取计量明细")
