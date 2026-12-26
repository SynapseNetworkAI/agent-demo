"""第 06、07 题的仓储协议。Worker 的 SQLite 实现见 persistence/sqlite_worker.py。

每个写方法对应一个短事务。一个方法内要么全部成功，要么全部回滚。
模型请求、执行工具、测试、访问 Git 都放在事务外，避免长时间持有 SQLite 写锁。
"""

from dataclasses import dataclass
from typing import Protocol

from .entities import (
    AgentAttempt,
    Approval,
    Candidate,
    DeliveryOperation,
    OutboxEvent,
    TaskSpec,
    VerificationReport,
    WorkflowRun,
    WorkflowStep,
)
from .state import WorkflowEvent, WorkflowState


@dataclass(frozen=True, slots=True, kw_only=True)
class Lease:
    """领取成功后拿到的票据。finish 时要和数据库中最新的持有人、代次和版本核对。"""

    run_id: int  # 领到的工单编号，与 step_id 共同定位 workflow_steps 中的一行。
    step_id: str  # 本次有权处理的步骤编号，接管同一步时编号不变。
    owner: str  # 领取成功的 Worker 标识，续租和提交都要核对。
    epoch: int  # 领取时取得的代次，防止同名 Worker 持旧票据提交结果。
    lease_until: int  # 票据的 UTC 毫秒截止时间，到达该时刻即过期。
    run_version: int  # 领取事务提交后的任务版本。


@dataclass(frozen=True, slots=True, kw_only=True)
class RunSnapshot:
    """同一次读取中的任务、步骤和当前候选证据，避免把新候选与旧报告拼在一起。"""

    run: WorkflowRun  # 本次读取的任务主记录，包含阶段、版本和当前候选指针。
    steps: tuple[WorkflowStep, ...]  # 按创建顺序列出的全部步骤，领取后按票据中的 step_id 找当前步骤。
    candidate: Candidate | None  # run.candidate_sha 指向的候选。首次执行前为空，修复时可能仍是旧提交。
    report: VerificationReport | None  # 当前候选最近的报告，审批后固定为审批所引用的那份。未验收时为空。
    approval: Approval | None  # 当前候选的授权记录，自动验收通过后由系统登记。
    operation: DeliveryOperation | None  # 当前候选的交付记录，尚未登记交付意图时为空。
    last_seq: int  # 看板从这个位置之后拉取增量事件。
    failed_attempt: AgentAttempt | None = None  # 末步失败时同一快照内的最新尝试，不直接暴露给浏览器。


@dataclass(frozen=True, slots=True, kw_only=True)
class StepResult:
    """Worker 完成一步后提交的证据。仓储要校验步骤类型和事件所需的数据。

    PATCH_READY 需要 turn_id 和真实候选，VERIFIED 需要当前候选的通过报告。
    核对远端时附上原操作的更新结果。event 为空表示暂不能迁移，例如测试环境
    缺失，此时应记录错误、结束本次领取并暂停处理，不得冒充 TEST_FAILED。
    """

    event: WorkflowEvent | None  # 交给状态机的事件，缺少足够证据时可留空并记录暂停原因。
    turn_id: str | None = None  # 已保存的执行轮次。即使未生成候选，也可凭它查看回答。
    candidate: Candidate | None = None  # 仅携带属于本任务、本步骤的有效提交，供后续验收。
    report: VerificationReport | None = None  # 独立验收产生的报告，必须对应被检查的候选。
    operation: DeliveryOperation | None = None  # 交付或核对远端的结果，沿用原 operation_id。
    error: str | None = None  # 供看板展示的受阻或暂停原因，写入前应脱敏。


class WorkerStore(Protocol):
    """Worker 所需的最小存储接口。轮询、领取、续租和提交都可单独测试。

    get 复用已有 SQLiteTaskStore 的读快照能力。其余方法的手写位置见
    sqlite_worker.py。所有 now、ttl、lease_until 都以毫秒表示。
    """

    def get(self, run_id: int) -> RunSnapshot | None:
        """在同一读事务内取详情。找不到任务时返回 None，权限检查交给服务层。"""
        ...

    def next_step(self, *, now: int) -> WorkflowStep | None:
        """寻找可调度的步骤。读到它不代表领到了它，多个 Worker 可能同时看到同一行。"""
        ...

    def claim(self, run_id: int, step_id: str, worker: str, *,
              now: int, ttl: int) -> Lease | None:
        """条件领取待执行或已过期的步骤，递增 epoch 并登记持有人和到期毫秒数。

        设置了 next_retry_at 的步骤只有到期后才能领取，成功时原子清空等待时间。
        仅工单首次领取应用 CLAIMED。技术重试、过期接管和领取修复步骤均不重复触发。
        竞争失败返回 None，成功后先提交事务再执行工作。
        """
        ...

    def renew(self, ticket: Lease, *, now: int, ttl: int) -> Lease | None:
        """有效的最新票据才能续租。ttl 为正整数毫秒，新的有效期从 now 起算。

        只延长，不缩短。有效期无需延长时返回仍有效的票据。失效时返回 None，
        调用方停止提交。当数据库不可用时保留异常，由心跳线程报告并停止提交。
        """
        ...

    def authorize_send(self, ticket: Lease, operation_id: str, *, now: int, claim_send: bool) -> bool:
        """核验交付租约，发起建 PR 请求前仅允许一个持有人登记 SENDING。"""
        ...

    def finish(self, ticket: Lease, *, now: int, result: StepResult) -> bool:
        """核对票据、期限和版本，过期或重复提交返回 False，不留下任何部分结果。

        核验证据后调用 transition，并在同一事务保存步骤结果、任务版本、
        必要的预算扣减、后续步骤和事件。只有执行步骤可以写 turn_id。
        """
        ...


class WorkflowStore(WorkerStore, Protocol):
    """完整工作流的仓储协议，包含 WorkerStore 的全部方法和看板、审批、交付操作。

    Python 的结构化协议允许具体类只满足自己需要的那部分接口。
    练习领取任务时只依赖 WorkerStore，无需提前实现审批和远端写入。
    """

    def create(self, spec: TaskSpec, *, submitted_by: str, request_id: str,
               now: int) -> WorkflowRun:
        """分配新 session_id，原子写入 PENDING 任务、execute-1 与提交事件。

        同一人重发同一请求要返回原任务。相同请求 ID 却更改输入应报告冲突。
        不从客户端接收 session_id，防止任务意外接入其他人的聊天记录。
        """
        ...

    def list_runs(self, *, submitted_by: str, status: WorkflowState | None,
                  q: str | None, limit: int, offset: int) -> tuple[WorkflowRun, ...]:
        """按用户和条件过滤，按 updated_at、run_id 降序排列，分页时不读取消息正文。"""
        ...

    def events(self, run_id: int, *, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """取 seq 严格大于游标的连续事件，按序号升序，首次查询从 0 开始。"""
        ...

    def mark_sending(self, ticket: Lease, *, operation_id: str, now: int) -> bool:
        """写远端前只允许有效持有人把待发送操作改为 SENDING，重复请求返回 False。

        这里只登记发送意图，不访问 Git。接管时发现已发送或结果不明，先走核对。
        """
        ...

    def decide(self, approval: Approval, *, expected_version: int) -> WorkflowRun:
        """在一个事务中核对版本、等待审批状态、当前 SHA 和通过报告，记录人工决定。

        批准时一并创建唯一的待交付操作、交付步骤与事件。拒绝时进入 CANCELLED。
        相同请求先核对是否已经受理，避免把同一次重发误判为新版本冲突。
        """
        ...

    def request_reconciliation(self, run_id: int, *, operation_id: str, request_id: str,
                               expected_version: int, now: int) -> WorkflowRun:
        """仅为 UNKNOWN 的原操作登记核对步骤和事件，按请求去重，不能排入新建 PR 步骤。"""
        ...
