"""EXECUTE 步骤的退避与恢复决策。只读取传入的事实，不访问数据库或外部 SDK。"""

from dataclasses import dataclass
from enum import StrEnum

from .entities import AgentAttempt, AttemptErrorCode, AttemptFailure, AttemptStatus, StepKind, StepStatus
from .state import WorkflowState
from .store import RunSnapshot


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

    @staticmethod
    def has_attempts_left(attempt_no: int, *, max_attempts: int) -> bool:
        """失败入队和接管复核共用同一条次数规则。只比较次数，不判断请求是否安全。"""
        # attempt_no 从 1 开始，首次调用也占一次。单纯接管只增加 epoch，
        # 验收失败后的修复才涉及 retries_left，这两个字段都不能代替 attempt_no。
        if type(attempt_no) is not int or attempt_no <= 0:
            raise ValueError("尝试序号必须是正整数")
        if type(max_attempts) is not int or max_attempts <= 0:
            raise ValueError("尝试次数上限必须是正整数")
        return attempt_no < max_attempts

    def next_retry_at(self, attempt_no: int, *, now: int, max_attempts: int) -> int | None:
        """练习 2a。计算最早可再次领取的绝对毫秒时间，不休眠、不读系统时钟。

        attempt_no 是刚刚失败的序号，首次是 1。达到上限返回 None，否则选对应
        延迟并把 now + 延迟向上对齐到整秒，恰好整秒时保持不变。序号、上限、
        延迟须为正整数，空延迟表或无效参数抛 ValueError。仅对安全失败调用。
        """
        # 不接受 0、负数、浮点数或布尔值，避免配置错误导致立即反复领取。
        if not self.delays_ms or any(type(delay) is not int or delay <= 0 for delay in self.delays_ms):
            raise ValueError("至少配置一档延迟，且每档延迟必须是正整数")
        if not self.has_attempts_left(attempt_no, max_attempts=max_attempts):
            return None

        # 第 1 次失败取下标 0。次数上限大于延迟档数时，继续使用最后一档。
        delay = self.delays_ms[min(attempt_no, len(self.delays_ms)) - 1]
        # next_retry_at 只保存整秒。9001 毫秒应存为 10000，恰好 9000 则保持原值。
        return ((now + delay + 999) // 1000) * 1000


@dataclass(frozen=True, slots=True)
class RetryEvidence:
    """旧记录核实后的新证据。绑定完整旧尝试，避免将别的调用的结论用于当前重试。"""

    original: AgentAttempt
    failure: AttemptFailure


def manual_retry_allowed(snapshot: RunSnapshot, evidence: RetryEvidence | None = None) -> bool:
    """详情页与写事务共用同一规则，只重排能证明可安全执行的原步骤。"""
    run, last = snapshot.run, snapshot.failed_attempt
    if not snapshot.steps or snapshot.approval or snapshot.operation:
        return False
    step = snapshot.steps[-1]
    if (step.run_id != run.run_id or step.kind is not StepKind.EXECUTE
            or step.status is not StepStatus.FAILED or step.epoch < 1
            or step.turn_id is not None or step.owner is not None or step.lease_until is not None
            or any(s.status in (StepStatus.PENDING, StepStatus.RUNNING) for s in snapshot.steps)
            or (snapshot.candidate is not None and snapshot.candidate.step_id == step.step_id)):
        return False
    if last is not None and (
            (last.run_id, last.step_id) != (run.run_id, step.step_id) or last.epoch > step.epoch
            or last.harness_profile != run.harness_profile or last.result_ref is not None
            or last.turn_id is not None or run.external_session_id not in (None, last.sdk_session_id)):
        return False

    # 仓库准备在 begin 之前。当前代没有登记，不能伪造一次 SDK 失败或靠匹配 Git 文案授权。
    # 旧代可能已经获得重试资格，随后又在 Git 阶段失败。沿用 Worker 的恢复判断，
    # 保留旧代凭据及次数。STEP_PAUSED、未知结果和已完成的调用均不能从这里重发。
    if last is None or last.epoch < step.epoch:
        if (run.status is not WorkflowState.BLOCKED or step.purpose is None
                or run.external_session_id is not None):
            return False
        action = RecoveryManager().decide(last, max_attempts=step.max_attempts)
        return action in (RecoveryAction.EXECUTE, RecoveryAction.RETRY)

    # 当前代已登记过调用。只有明确拒绝或有独立证据，才可放开该调用的重试标记。
    if last.retryable or not RetryPolicy.has_attempts_left(last.attempt_no, max_attempts=step.max_attempts):
        return False
    if run.status is WorkflowState.BLOCKED and last.status is AttemptStatus.FAILED:
        return last.error_code in (AttemptErrorCode.BEFORE_INPUT, AttemptErrorCode.SDK_REJECTED)
    # 只有适配器从旧会话独立核实了首次拒绝，才允许将原来的 UNKNOWN 更正为 FAILED。
    return (run.status is WorkflowState.EXECUTING and last.status is AttemptStatus.UNKNOWN
            and last.error_code is AttemptErrorCode.INTERRUPTED and evidence is not None
            and evidence.original == last and evidence.failure.status is AttemptStatus.FAILED
            and evidence.failure.error_code is AttemptErrorCode.SDK_REJECTED)


class RecoveryManager:
    """将数据库事实转换成动作。纯决策可以脱离 Worker、网络和真实时钟测试。"""

    def decide(self, latest: AgentAttempt | None, *, max_attempts: int,
               evidence_verified: bool = False) -> RecoveryAction:
        """根据最近一次登记选择接管动作。只返回建议，不会修改任务或消耗尝试次数。

        latest 是同一工单、步骤和执行配置下的最新尝试，由调用方查询并核对。
        max_attempts 取自当前步骤，包含首次调用。只有发起新尝试才消耗次数。
        evidence_verified 表示调用方已经独立核实了本轮会话、回执和实际产物，
        只影响旧成功结果的采纳，不能授权重发结果未知的请求。

        record_failure 负责结束一次已知失败。进程中断可能根本来不及执行它，
        因此接管时还要区分首次执行、暂停核查、恢复成功、重试和阻塞。
        本方法不替代 claim 的到期检查或 begin 的事务内复核。
        """
        # 1. A 领到步骤，在 begin 前退出。B 虽然是第 2 代持有人，却还没有
        # 发过第 1 次请求。只有查询成功且确实没有登记时，调用方才可传 None。
        if latest is None:
            return RecoveryAction.EXECUTE

        # 2. A 可能在发送前退出，也可能已经调用写工具，只是没来得及记录结果。
        # STARTED 表示只看到登记，UNKNOWN 表示已经记录了不确定的结果。
        # 两者都不能靠租约到期、剩余次数或猜测来证明重发安全。
        if latest.status in (AttemptStatus.STARTED, AttemptStatus.UNKNOWN):
            return RecoveryAction.PAUSE

        # 3. A 已 complete，但在 finish 前退出。B 应尝试复用成功回执。
        # 外部核验由调用方完成。这里还要防止旧记录缺少会话、轮次或结果引用。
        # RESTORE 只补交已核实的结果，不调用 SDK，因此最后一次成功也可以恢复。
        if latest.status is AttemptStatus.COMPLETED:
            if not evidence_verified:
                return RecoveryAction.PAUSE
            if not latest.sdk_session_id or not latest.turn_id or not latest.result_ref:
                return RecoveryAction.PAUSE
            return RecoveryAction.RESTORE

        # 4. 只有明确失败才讨论重试。直接使用 record_failure 保存的 retryable，
        # 不重新解析 SDK 错误，也不再计算 next_retry_at。后者由领取事务检查。
        # 即使之前已安排重试，仍要用本次读取的步骤上限核对剩余额度。
        if latest.status is AttemptStatus.FAILED:
            if not latest.retryable:
                return RecoveryAction.BLOCK
            if not RetryPolicy.has_attempts_left(latest.attempt_no, max_attempts=max_attempts):
                return RecoveryAction.BLOCK
            return RecoveryAction.RETRY

        # 状态枚举扩展时显式暴露遗漏，避免把无法识别的日志当成可以再次执行。
        raise ValueError(f"无法识别的执行尝试状态：{latest.status!r}")
