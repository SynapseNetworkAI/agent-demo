"""自研 Harness 的整轮用量适配器。仅接收一次 run 的返回值，不遍历旧会话。"""

from dataclasses import dataclass

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_harness import RunResult

from ..timestamps import db_time
from .models import Granularity, ModelUsage, UsageBatch


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalTurn:
    """RunResult 本身不包含供应商、模型及计价时刻，调用方从本次执行上下文补齐。"""

    provider: str
    model: str
    at_ms: int         # 本轮实际发生时间，Unix 毫秒。
    result: "RunResult"  # usage 可能为 None，即使 finish_reason 是 completed。


class LocalUsageAdapter:
    """整轮统计时不能将一次 SDK 输入当成一次模型请求。"""

    def extract(self, source: LocalTurn, *, invocation_id: str) -> UsageBatch:
        """返回 TURN 批次，应有一条 @turn。没有 usage 时保留空批次，不能补出免费行。

        TokenUsage 的 input_tokens 是输入总数。先核对输入总数与输出之和，再保留
        output_tokens、total_tokens 和整轮 duration_ms。三项输入拆分均未知，留空。
        使用 db_time(source.at_ms) 构造 created_at，耗时 duration_ms 不做日期转换。
        不根据 model_calls 平摊数据，不用上下文窗口估算量代替回执。
        """
        usage = source.result.usage
        records = ()
        if usage is not None:
            counts = (usage.input_tokens, usage.output_tokens, usage.total_tokens)
            if any(type(v) is not int or v < 0 for v in counts):
                raise ValueError("整轮用量必须是非负整数")
            if usage.input_tokens + usage.output_tokens != usage.total_tokens:
                raise ValueError("整轮总量与输入、输出不符")
            if type(source.at_ms) is not int:
                raise ValueError("整轮时间必须是整数毫秒")
            # 用固定的 @turn 标记本轮汇总，同一尝试重复上报时可识别为同一条记录。
            # SDK 没有拆分缓存命中情况，将分项留空，避免把全部输入按未命中价格计算。
            item = ModelUsage(
                source_call_id="@turn", provider=source.provider, model=source.model,
                created_at=db_time(source.at_ms), duration_ms=source.result.duration_ms,
                input_tokens=None, cache_read_tokens=None, cache_write_tokens=None,
                output_tokens=usage.output_tokens, total_tokens=usage.total_tokens,
            )
            item.validate()
            records = (item,)
        # 即使没有收到用量，也知道每轮应有一份回执。期望 1、实收 0 能让前端显示采集缺口。
        return UsageBatch(invocation_id=invocation_id, granularity=Granularity.TURN,
                          expected_count=1, records=records)
