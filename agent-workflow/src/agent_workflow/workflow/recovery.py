"""EXECUTE 的恢复练习。只描述决策，不持有数据库连接，也不调用外部 SDK。"""

from dataclasses import dataclass
from enum import StrEnum

from .entities import AgentAttempt


class RecoveryAction(StrEnum):
    """接管后允许 Worker 执行的动作。不同于工单阶段 WorkflowState。"""

    EXECUTE = "EXECUTE"  # 已知所有调用均先登记，且这一步从未登记过。
    RETRY = "RETRY"  # 已确认失败，仍有预算。领取事务还必须检查等待时间。
    RESTORE = "RESTORE"  # 已独立核对旧成功与步骤产物，只补提结果。
    PAUSE = "PAUSE"  # 证据不足，等待核对，绝不自动重发。
    BLOCK = "BLOCK"  # 已知不可重试或预算用尽，交给状态机处理。


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """首次失败等待 5 秒，第二次等待 30 秒。超过档数沿用最后一档。"""

    delays_ms: tuple[int, ...] = (5_000, 30_000)

    def next_retry_at(self, attempt_no: int, *, now: int, max_attempts: int) -> int | None:
        """练习 2a。计算最早可再次领取的绝对毫秒时间，不休眠、不读系统时钟。

        attempt_no 是刚刚失败的序号，首次是 1。达到上限返回 None，否则选对应
        延迟并把 now + 延迟向上对齐到整秒，恰好整秒时保持不变。序号、上限、
        延迟须为正整数，空延迟表或无效参数抛 ValueError。仅对安全失败调用。
        """
        raise NotImplementedError("练习 2a：退避时间与总尝试次数")


class RecoveryManager:
    """将数据库事实转换成动作。纯决策可以脱离 Worker、网络和真实时钟测试。"""

    def decide(self, latest: AgentAttempt | None, *, max_attempts: int,
               evidence_verified: bool = False) -> RecoveryAction:
        """练习 2b。先判断证据，再判断是否还能发起新尝试。

        调用方必须已核对任务、配置及日志覆盖范围。仅在确认所有业务输入前均会
        登记时，None 才代表首次执行。STARTED 和 UNKNOWN 都需要暂停核实。
        COMPLETED 即使次数已满也能恢复，但要求已核实本步骤的受控结果引用、
        会话和真实产物。FAILED 仅在 retryable 且次数未满时允许重试。
        本方法不查库，不能代替 claim 的到期检查或 begin 的事务内复核。
        """
        raise NotImplementedError("练习 2b：按最后一条尝试判断接管动作")
