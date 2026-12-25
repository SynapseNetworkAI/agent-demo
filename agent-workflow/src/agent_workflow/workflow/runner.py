"""工作流与引擎之间的接口。手写位置见 worker.py 和 executor.py，协议中不写业务逻辑。"""

from dataclasses import dataclass
from typing import Protocol

from .entities import AttemptFailure, Candidate, DeliveryOperation, VerificationReport, WorkflowRun, WorkflowStep


class ExecutionInterrupted(RuntimeError):
    """外部调用未得到可信结果。消息必须脱敏，Worker 只登记暂停，不自动重试。"""


class AttemptInterrupted(ExecutionInterrupted):
    """练习 3。已登记的尝试中断。适配器只描述事实，最终调度由持票的 Worker 决定。"""

    invocation_id: str  # begin 的返回值，不能用会话编号或正在处理的步骤编号替代。
    failure: AttemptFailure  # 仅携带可公开的分类和短句，不带 SDK 原始异常对象。

    def __init__(self, invocation_id: str, failure: AttemptFailure) -> None:
        """保存两个字段，交给父类的展示文案仅用 failure.error_message。

        适配器尚未取得调用编号、失租或已有 COMPLETED 时不创建这个异常。
        run_once 须先捕获本子类，再捕获通用 ExecutionInterrupted。
        """
        raise NotImplementedError("练习 3：携带本次调用编号和脱敏的失败事实")


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentResult:
    """一次执行的结果。回答和轮次来自执行器，候选来自受控工作区。"""

    turn_id: str  # 已确认执行记录的追踪号。自研使用引擎轮次号，DeepSeek 另存 external_turn。
    answer: str  # 本次执行返回的最终回答，不作为提交证明。
    candidate: Candidate | None  # 工作区核实的本步提交。只有文本回答时可为空。


class AgentExecutor(Protocol):
    """Worker 的执行接口。每种适配器自行处理所用 SDK 的输入与结果。"""

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """处理一次 EXECUTE。首次成功时绑定 SDK 会话，后续恢复它并返回本轮凭据与最终回答。

        执行成功后由适配器另行核对本步骤的候选，不能从自然语言中猜测提交 SHA。
        本地执行器使用 HarnessSession.run。Worker 不需要知道引擎参数或 SDK 内部如何保存会话。

        本协议不持有数据库写锁，也不负责把任务状态改成 VERIFYING。
        """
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

    def run_once(self, worker: str) -> bool:
        """尝试领取并处理一个步骤。没有可执行工作或竞争失败时返回 False。

        用 WorkerStore 查任务与租约，按已开放的步骤类型选择执行器或验收器，
        再用 finish 提交证据。首轮 prompt 来自标题和验收条件，修复轮追加失败
        报告与候选引用。人工审批交由 API 处理，不要让 Worker 一直占着租约等待。
        返回 True 表示本次步骤结果已提交，记录阻塞也算已提交。失租时返回 False。
        交付与核对由后续练习接入。空闲等待由 PollingWorker 负责。
        """
        ...
