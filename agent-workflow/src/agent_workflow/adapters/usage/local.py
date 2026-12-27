"""自研 Harness 的整轮用量适配器。仅接收一次 run 的返回值，不遍历旧会话。"""

from dataclasses import dataclass

from agent_harness import RunResult

from ...metering import UsageBatch


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalTurn:
    """RunResult 本身不包含供应商、模型及计价时刻，调用方从本次执行上下文补齐。"""

    provider: str
    model: str
    at_ms: int         # 本轮实际发生时间，Unix 毫秒。
    result: RunResult  # usage 可能为 None，即使 finish_reason 是 completed。


class LocalUsageAdapter:
    """13.2 练习。整轮统计时不能将一次 SDK 输入当成一次模型请求。"""

    def extract(self, source: LocalTurn, *, invocation_id: str) -> UsageBatch:
        """返回 TURN 批次，应有一条 @turn。没有 usage 时保留空批次，不能补出免费行。

        TokenUsage 的 input_tokens 是输入总数。先核对输入总数与输出之和，再保留
        output_tokens、total_tokens 和整轮 duration_ms。三项输入拆分均未知，留空。
        不根据 model_calls 平摊数据，不用上下文窗口估算量代替回执。
        """
        raise NotImplementedError("13.2 提取自研 Harness 的整轮用量")
