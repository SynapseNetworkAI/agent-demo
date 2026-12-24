"""看板的领域数据。字段说明与 sql/schema.sql 一起阅读。

一个冻结对象表示某一时刻的快照。写入成功后重新读取新版本，避免就地修改
旧对象而误以为数据库已经更新。所有时间字段均用 UTC Unix 毫秒。
这个模块只依赖 Python 标准库和现有状态机，不依赖 FastAPI 或 SQLite。
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .state import WorkflowState

# 第一版沿用 agent-web/src/domain.ts 的选项。角色只选择受控配置，不授予权限。
TaskKind = Literal["新功能", "缺陷修复", "优化", "文档", "测试"]
Priority = Literal["高", "中", "低"]
AgentRole = Literal["Code Agent", "Core Agent", "Test Agent", "Docs Agent", "Ops Agent"]


class StepKind(StrEnum):
    """Worker 要做的工作。等待人工审批时没有需要占用 Worker 的步骤。"""

    EXECUTE = "EXECUTE"  # 首次生成候选或根据失败报告修复，一步对应一次 run。
    VERIFY = "VERIFY"  # 在独立环境检查指定候选。
    DELIVER = "DELIVER"  # 处理已授权的草稿 PR 写入意图。
    RECONCILE = "RECONCILE"  # 只查询已有操作的远端结果。


class StepStatus(StrEnum):
    """单步执行进度。例如验收器正常跑完并发现缺陷，步骤成功，报告仍是 FAIL。"""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class Verdict(StrEnum):
    """只有确定的 PASS 才能进入人工审批。环境不完整时保留证据，别猜测结果。"""

    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"


class Decision(StrEnum):
    """人的意图。服务端验证权限、版本和证据后才能产生 APPROVED 或 REJECTED。"""

    APPROVE = "APPROVE"
    REJECT = "REJECT"


class DeliveryStatus(StrEnum):
    """单次交付的状态。远端写入响应丢失时要保留同一个 operation_id。"""

    PENDING = "PENDING"
    SENDING = "SENDING"
    UNKNOWN = "UNKNOWN"
    CONFIRMED = "CONFIRMED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskSpec:
    """创建时就确定的任务输入。任务表将这些字段直接存成列。

    使用关键字传参，避免把两个字符串传反。repository 和 target_branch
    还需由服务端校验允许范围，不能直接拼接进命令或文件路径。
    """

    title: str
    criteria: str  # 可供独立核对的验收条件，如三个磁盘边界值。
    kind: TaskKind
    priority: Priority
    agent: AgentRole
    repository: str
    target_branch: str


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRun(TaskSpec):
    """workflow_runs 一行对应一张任务卡。一次任务可以多次调用 engine.run。"""

    run_id: int  # 看板 Task.id。AG-17 是显示格式，数据库中只存 17。
    session_id: str  # 唯一主会话。修复继续使用它，完整原文由 Session 管理。
    submitted_by: str  # 由服务端确认的用户身份。
    request_id: str  # 同一提交人重发相同创建请求时复用，避免一键生成两张卡。
    status: WorkflowState
    version: int  # 并发更新时用于检查界面读到的快照是否仍有效。
    retries_left: int  # 剩余修复机会，与引擎 max_steps 分开计数。
    candidate_sha: str | None  # 当前候选的完整提交 SHA，首次执行前为空。
    created_at: int
    updated_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowStep:
    """workflow_steps 记录一次可领取的工作，主键为 (run_id, step_id)。"""

    run_id: int
    step_id: str  # execute-1 和 execute-2 是两次工作。接管 execute-1 时沿用其编号。
    kind: StepKind
    status: StepStatus
    owner: str | None  # 仅 RUNNING 期间有持有人。
    epoch: int  # 每次领取递增。即使 Worker 同名，旧票据也不能提交。
    lease_until: int | None  # 到这个时刻就已过期。
    turn_id: str | None  # 执行步骤完成后，用任务的 session_id 配合它查询本轮消息。
    error: str | None  # 可展示的错误摘要。
    created_at: int
    updated_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    """workflow_candidates 记录受控工作区实际生成的候选，每次修复保留旧版本。"""

    run_id: int
    candidate_sha: str  # 不使用前端演示中的 12 位缩写作为审批依据。
    step_id: str  # 哪一个 EXECUTE 步骤产出了它。
    source_branch: str
    diff_ref: str  # 由服务端解析的差异引用，详情接口只返回允许查看的内容。
    created_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckResult:
    """一项确定的检查结果。多项一起编码为 checks_json 数组，便于看板逐条显示。"""

    label: str
    passed: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class VerificationReport:
    """workflow_reports 的验收证据。只有必测项齐全且全部通过才能判定 PASS。"""

    report_id: str
    run_id: int
    candidate_sha: str
    verdict: Verdict
    checks: tuple[CheckResult, ...]  # 仓储负责与 checks_json 互转。
    evidence_ref: str  # 原始测试报告的受控引用。
    created_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Approval:
    """workflow_approvals 记录针对一份通过报告的最终决定，包括人工拒绝。"""

    run_id: int
    candidate_sha: str
    report_id: str
    request_id: str
    reviewer: str  # 从服务端身份上下文取得，不能由表单冒充。
    decision: Decision
    comment: str | None
    created_at: int
    report_verdict: Literal["PASS"] = "PASS"  # 配合复合外键，禁止使用未通过的报告。


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryOperation:
    """workflow_operations 保留写入意图和核对结果，UNKNOWN 时不生成第二个操作。"""

    operation_id: str
    run_id: int
    candidate_sha: str
    status: DeliveryStatus
    pr_number: int | None
    pr_url: str | None
    remote_sha: str | None  # 远端实读的 head。确认前还要核对目标仓库、分支和草稿属性。
    created_at: int
    updated_at: int
    decision: Literal["APPROVE"] = "APPROVE"  # 只允许关联已经批准的候选。


@dataclass(frozen=True, slots=True, kw_only=True)
class OutboxEvent:
    """workflow_outbox 的持久事件。看板按 seq 增量拉取，消费者按 event_id 去重。"""

    event_id: str
    run_id: int
    seq: int  # 每个任务从 1 递增，与 Session 内 position 没有对应关系。
    event_type: str  # 既有 WorkflowEvent，也有 SUBMITTED 等无需迁移的通知。
    run_version: int
    request_id: str | None
    detail: str  # 可公开的简要说明，原始模型请求留在会话内部。
    created_at: int
    dispatched_at: int | None  # 投递成功才填写，仍保留该行供时间线查询。
