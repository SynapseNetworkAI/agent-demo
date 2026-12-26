"""工作流与引擎之间的接口。调度与执行分别见 scheduling/runner.py 和 execution/executor.py，协议中不写业务逻辑。"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from ..domain.entities import (
    AttemptErrorCode,
    AttemptFailure,
    AttemptStatus,
    Candidate,
    DeliveryOperation,
    VerificationReport,
    WorkflowRun,
    WorkflowStep,
)
from ..domain.errors import ExecutorUnavailableError, HarnessFailure


class WorkerOutcome(StrEnum):
    """描述一次调度的结果，和工单的 WorkflowState、步骤的 StepStatus 分开。

    调用方应显式比较枚举。COMPLETED 仅表示本步骤成功提交，后续仍可能需要独立验收。
    基础设施无法工作时直接抛异常，不能把故障转换成 IDLE。
    """

    IDLE = "IDLE"                      # 队列中没有当前 Worker 能处理的候选。
    CLAIM_CONFLICT = "CLAIM_CONFLICT"  # 查到候选，但 claim 复查时已不能领取。
    LEASE_LOST = "LEASE_LOST"          # 曾拿到票据，后来失效或提交被拒绝。
    COMPLETED = "COMPLETED"            # 本步骤的成功结果已落库。
    BLOCKED = "BLOCKED"                # 已提交明确的受阻事件，例如缺少 Git 候选。
    PAUSED = "PAUSED"                  # 已记录暂停，需要核实是否有外部副作用。
    RETRY_SCHEDULED = "RETRY_SCHEDULED"  # 已释放租约，等待 next_retry_at 到期后重新竞争。


class AttemptInterrupted(HarnessFailure):
    """已登记的尝试中断。适配器只描述事实，最终调度由持票的 Worker 决定。"""

    invocation_id: str  # begin 的返回值，不能用会话编号或正在处理的步骤编号替代。
    failure: AttemptFailure  # 仅携带可公开的分类和短句，不带 SDK 原始异常对象。

    def __init__(self, invocation_id: str, failure: AttemptFailure) -> None:
        """保存两个字段，交给父类的展示文案仅用 failure.error_message。

        适配器尚未取得调用编号、失租或已有 COMPLETED 时不创建这个异常。
        run_once 捕获 ExecutionInterrupted 后，优先识别本子类并保留这两个字段。
        """
        failure.validate()
        # Worker 用这两个字段定位本次登记。str(exc) 只给看板展示安全短句。
        self.invocation_id = invocation_id
        self.failure = failure
        super().__init__(failure.error_message)

    @classmethod
    def unknown(cls, invocation_id: str, message: str, *,
                code: AttemptErrorCode = AttemptErrorCode.INVALID_RECEIPT,
                finish_reason: str | None = None) -> "AttemptInterrupted":
        """业务输入可能已被处理。只带回已脱敏的事实，等待 Worker 停止心跳后再落库。"""
        return cls(invocation_id, AttemptFailure(
            status=AttemptStatus.UNKNOWN, error_code=code, error_message=message, finish_reason=finish_reason,
        ))


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentResult:
    """一次执行的结果。回答和轮次来自执行器，候选来自受控工作区。"""

    turn_id: str  # 已确认执行记录的追踪号。自研使用引擎轮次号，DeepSeek 另存 external_turn。
    answer: str  # 本次执行返回的最终回答，不作为提交证明。
    candidate: Candidate | None  # 工作区核实的本步提交。只有文本回答时可为空。


@dataclass(frozen=True, slots=True)
class HealthCheckResult:
    """一次就绪检查的结果。只描述此刻能否领取工作，不能替代 Agent 的执行回执。"""

    healthy: bool  # False 时保留排队状态，不产生租约、执行尝试或失败事件。
    message: str   # 可以直接写入日志的短句，不能携带密钥、请求地址或远端错误正文。
    retryable: bool = False  # 仅指服务探测能否退避后重试，与业务尝试次数无关。
    # 当探测把底层异常转为检查结果时，保留已经脱敏的调用位置。普通 HTTP 状态没有底层异常。
    probe_trace: str = field(default="", repr=False, compare=False)

    def raise_if_unhealthy(self) -> None:
        """手动检查和自动检查共享同一异常语义，避免一个返回失败、另一个返回空闲。"""
        if not self.healthy:
            raise ExecutorUnavailableError(self.message, retryable=self.retryable, probe_trace=self.probe_trace)


class AgentExecutor(Protocol):
    """Worker 的执行接口。每种适配器自行处理所用 SDK 的输入与结果。"""

    def initialize(self) -> None:
        """Worker 启动时检查静态依赖。可以重复调用，不创建任务会话或发送模型请求。

        缺少运行时、会话库未隔离等部署问题应在进入队列前报错。
        """
        ...

    def health_check(self) -> HealthCheckResult:
        """只读探测当前执行后端。由 Worker 控制检查频率，适配器不自行循环重试。"""
        ...

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """处理一次 EXECUTE。首次成功时绑定 SDK 会话，后续恢复它并返回本轮凭据与最终回答。

        执行成功后由适配器另行核对本步骤的候选，不能从自然语言中猜测提交 SHA。
        本地执行器使用 HarnessSession.run。Worker 不需要知道引擎参数或 SDK 内部如何保存会话。

        本协议不持有数据库写锁，也不负责把任务状态改成 VERIFYING。
        """
        ...

    def close(self) -> None:
        """退出 Worker 时释放资源。初始化中途失败时也应能安全调用。"""
        ...


class Verifier(Protocol):
    """独立核对指定版本，不能让生成候选的模型自行宣告通过。"""

    def verify(self, run: WorkflowRun, candidate: Candidate) -> VerificationReport:
        """按验收条件运行受控检查，报告绑定 run_id 和完整 SHA，区分失败与证据不足。"""
        ...


class DraftGateway(Protocol):
    """草稿交付边界。具体适配器需要核对仓库、来源、目标分支、候选和草稿属性。"""

    def create_draft(self, run: WorkflowRun, candidate: Candidate,
                     operation: DeliveryOperation) -> DeliveryOperation:
        """只处理已获批准且首次登记发送的操作。响应丢失时保留原 ID 并报告 UNKNOWN。"""
        ...

    def lookup(self, run: WorkflowRun, candidate: Candidate,
               operation: DeliveryOperation) -> DeliveryOperation:
        """只读核对原操作。暂时查不到不能据此重建草稿，发现不匹配要记录冲突。"""
        ...


class WorkflowRunner(Protocol):
    """单个后台 Worker 的入口。先练习执行一步，无需在线程里编写无限循环。"""

    def run_once(self, worker: str) -> WorkerOutcome:
        """尝试领取并处理一个步骤。区分空闲、竞争失败、失租和四种已提交结果。

        用 WorkerStore 查任务与租约，按已开放的步骤类型选择执行器或验收器，
        再用 finish 提交证据。首轮 prompt 来自标题和验收条件，修复轮追加失败
        报告与候选引用。验收通过会自动安排草稿交付，未知结果只核对原操作。
        领取前检查、续租或持久化出错时抛异常，外层决定退出或退避。
        空闲等待由 PollingWorker 负责。
        """
        ...
