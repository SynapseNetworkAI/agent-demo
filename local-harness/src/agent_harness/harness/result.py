"""对外只暴露一次输入的结果。工单、租约、Git 提交都由调用方管理。"""

from dataclasses import dataclass
from enum import StrEnum


class FinishReason(StrEnum):
    """一次 Agent 调用的结束原因，独立于单次模型请求的 finish_reason。"""

    COMPLETED = "completed"  # 收到最终回答，完整轮次已经通过校验。
    MAX_STEPS = "max_steps"  # 决策次数耗尽，最后一次工具请求不会执行。
    TIMEOUT = "timeout"      # 同步调用到达时间预算，未保存半轮消息。
    CANCELLED = "cancelled"  # 调用方主动取消，保留给支持取消的执行器。


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsage:
    """本轮模型服务返回的实际用量。缺少可靠用量时整个 usage 为 None。"""

    input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineResult:
    """引擎知道自己生成的轮次号。无需从历史中猜测，也不在这里承诺已经落库。"""

    turn_id: str
    answer: str
    finish_reason: FinishReason
    model_calls: int  # 本轮 decide 次数，含最后一次产生 Answer 的决策。
    tool_calls: int   # 实际进入本地工具的次数。


@dataclass(frozen=True, slots=True, kw_only=True)
class RunResult:
    """SDK 返回的一轮执行结果。只有 completed 代表完整问答。"""

    session_id: str  # SDK 分配的会话号，Workflow 将它保存为 external_session_id。
    turn_id: str     # 每次输入独立生成。未完成时仅用于追踪，不能作为保存凭据。
    final_response: str
    finish_reason: FinishReason
    model_calls: int = 0
    tool_calls: int = 0
    usage: TokenUsage | None = None
    duration_ms: int | None = None  # 包含引擎执行与退出会话时保存消息的耗时。
