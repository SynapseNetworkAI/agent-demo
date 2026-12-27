"""FastAPI 的请求与响应模型。它们描述网络上的 JSON，领域实体见 workflow/domain/entities.py。

输入只开放用户可以填写的字段。输出单独列出可见字段，避免把内部凭据、工作目录、
租约持有人、原始模型响应和未脱敏日志一起返回浏览器。
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from ..metering import Coverage, PricingStatus, UsageStatus
from ..workflow.domain.repository import Repository, branch

from ..workflow.domain.entities import (
    AgentRole, Decision, DeliveryStatus, Priority, StepKind, StepPurpose, StepStatus, TaskKind, Verdict,
)
from ..workflow.domain.state import WorkflowState

# API 路径、请求体与响应中的任务编号使用同一类型。命令 ID 可由浏览器生成 UUID。
RunId = Annotated[int, Field(gt=0, description="任务编号，对应看板 Task.id")]
Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
CommitSha = Annotated[str, Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$",
                                 description="完整的小写提交 SHA，不能只传展示用的缩写")]
Action = Literal["APPROVE", "REJECT", "RECONCILE", "RETRY", "REVERIFY"]


class Command(BaseModel):
    """每个用户动作携带独立的请求 ID。同一动作因网络超时重发时必须沿用它。"""

    # 拒绝请求体中未声明的字段，例如伪造的 reviewer、status、session_id。
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: Identifier = Field(description="同一次操作重发时保持不变", examples=["create-17"])


class CreateTask(Command):
    """提交任务的表单。用户身份从可信的认证上下文取得，模型和密钥由后端选择。"""

    title: str = Field(min_length=1, max_length=100, description="任务标题")
    criteria: str = Field(min_length=1, max_length=800, description="可逐条核对的验收条件")
    kind: TaskKind = Field(description="任务类别")
    priority: Priority = Field(description="看板优先级")
    agent: AgentRole = Field(description="请求使用的角色，仍须校验角色权限")
    repository: str = Field(max_length=240, description="完整 GitHub HTTPS 或 SSH 地址")

    @field_validator("repository")
    @classmethod
    def check_repository(cls, value: str) -> str:
        return Repository.parse(value).address

    @field_validator("target_branch")
    @classmethod
    def check_branch(cls, value: str) -> str:
        return branch(value)

    target_branch: str = Field(min_length=1, max_length=200, description="允许交付的目标分支，如 main")


class VersionedCommand(Command):
    """用户看见的快照可能已经过期。写入时必须使用带版本条件的更新。"""

    expected_version: int = Field(gt=0, strict=True, description="最近一次读取详情时的 version")


class RetryTask(VersionedCommand):
    """重试当前失败的执行步骤。步骤、尝试、权限和配置均由服务端从快照恢复。"""


class CandidateCommand(VersionedCommand):
    """所有针对验收证据的命令均绑定弹窗里看到的版本、候选和报告。"""

    candidate_sha: CommitSha
    report_id: Identifier = Field(description="本次查看的验收报告编号")


class ReverifyTask(CandidateCommand):
    """重验原候选。请求不能指定测试命令、目录、分支或额外的修复次数。"""


class DecideTask(CandidateCommand):
    """审批时明确说明用户看到的候选和报告，以免旧页面批准新版本。"""

    decision: Decision = Field(description="批准或拒绝该候选")
    comment: str | None = Field(default=None, max_length=800, description="可选审批意见")


class ReconcileTask(VersionedCommand):
    """核对可能已生效的远端操作。前端只能引用已有操作。"""

    operation_id: Identifier = Field(description="从任务详情中取得的原交付编号")


class TaskReceipt(BaseModel):
    """命令提交成功后的回执。前端使用 run_id 查询后续进度。"""

    run_id: RunId
    session_id: str = Field(description="主会话标识，仅用于关联，不能作为授权凭据")
    status: WorkflowState
    version: int = Field(gt=0, description="这次提交后的任务版本")


class TaskCard(BaseModel):
    """列表项只携带看板字段，长文本、差异和调用记录按需加载。"""

    run_id: RunId
    title: str
    kind: TaskKind
    priority: Priority
    agent: AgentRole
    status: WorkflowState
    version: int
    updated_at: int = Field(description="最近更新的 UTC Unix 毫秒")
    step: str | None = None
    step_status: StepStatus | None = None
    step_purpose: StepPurpose | None = None
    error: str | None = None


class TaskPage(BaseModel):
    """按更新时间和任务编号倒序列出，下一页为空表示本次查询已结束。"""

    items: list[TaskCard]
    next_offset: int | None


class StepView(BaseModel):
    """步骤详情。只有已保存会话的执行步骤才有可供下钻的 turn_id。"""

    step_id: str
    kind: StepKind
    purpose: StepPurpose | None = None
    status: StepStatus
    turn_id: str | None
    error: str | None


class MoneyView(BaseModel):
    """费用来自写入时的价目快照。只返回币种和纳单位的精确值。"""

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    cost_amount: int = Field(ge=0, description="十亿分之一主币，JSON 使用十进制整数字符串")

    @field_serializer("cost_amount", when_used="json")
    def serialize_amount(self, amount: int) -> str:
        # 避免 JSON.parse 将大于 2**53 - 1 的整数舍入，聚合和计价仍由 Python 完成。
        return str(amount)


class CostSummaryView(BaseModel):
    """任务合计与每个步骤小计共用同一组字段。完整度只描述已经登记的尝试。"""

    coverage: Coverage
    attempt_count: int = Field(ge=0)
    complete_attempts: int = Field(ge=0, description="已完整采集且已全部计价的尝试数，保留原口径")
    usage_status: UsageStatus
    collected_attempts: int = Field(ge=0, description="已完整采集的尝试数，分母为 attempt_count")
    pricing_status: PricingStatus
    priced_records: int = Field(ge=0, description="有价格快照的记录数，分母为 record_count")
    missing_breakdown_records: int = Field(ge=0, description="未计价记录中缺少缓存拆分的条数")
    record_count: int = Field(ge=0, description="逐次调用明细和整轮汇总的合计行数")
    call_records: int = Field(ge=0, description="有逐次明细的模型调用次数")
    unpriced_records: int = Field(ge=0, description="已知用量中未计价的行数")
    known_tokens: int = Field(ge=0)
    known_costs: list[MoneyView]


class StepCostView(BaseModel):
    step_id: str
    purpose: StepPurpose | None
    summary: CostSummaryView


class TaskCostView(BaseModel):
    """只公开汇总值和步骤标识，不返回 SDK 消息或调用凭据。"""

    run_id: RunId
    summary: CostSummaryView
    steps: list[StepCostView]


class CheckView(BaseModel):
    label: str
    passed: bool


class ReportView(BaseModel):
    """报告与候选分开返回，候选已经产生但验收尚未结束时，report 可以为空。"""

    report_id: str
    candidate_sha: CommitSha
    verdict: Verdict
    checks: list[CheckView]
    created_at: int = Field(description="生成报告的 Unix 毫秒，区分同一候选的多次验收")
    diagnosis: str | None = Field(default=None, description="旧报告的加载错误摘要，不含原始日志")


class DeliveryView(BaseModel):
    """PR 处于 UNKNOWN 时，Worker 依据原 operation_id 自动核对。"""

    operation_id: Identifier
    status: DeliveryStatus
    pr_number: int | None
    pr_url: str | None
    remote_sha: CommitSha | None


class TaskDetail(TaskCard):
    """详情弹窗所需的服务端快照。每个写操作仍须在服务端再次校验权限与版本。"""

    session_id: str
    criteria: str
    repository: str
    target_branch: str
    retries_left: int
    steps: list[StepView]
    base_sha: CommitSha | None = Field(description="任务首次开发时固定的基线，未固定或不可读时为空")
    candidate_sha: CommitSha | None
    source_branch: str | None
    diff: str | None = Field(description="已脱敏的候选差异，不能返回任意文件地址")
    report: ReportView | None
    previous_reports: list[ReportView] = Field(default_factory=list, description="同一候选最近五份历史报告")
    decision: Decision | None
    delivery: DeliveryView | None
    allowed_actions: list[Action] = Field(description="当前用户在这个版本上可以操作的按钮")
    last_seq: int = Field(ge=0, description="这份快照覆盖到的最后一个事件序号")


class EventView(BaseModel):
    """业务事件流，按任务的 seq 排序。它不包含模型的逐条会话消息。"""

    event_id: str
    seq: int
    event_type: str
    run_version: int
    detail: str
    created_at: int


class MessageView(BaseModel):
    """一次执行内的可见消息。脱敏后再投影到这些字段，禁止直接序列化原始 Message。"""

    position: int = Field(description="在整个会话中的位置，从 0 开始")
    role: Literal["user", "assistant", "tool"]
    text: str = Field(description="脱敏后的对话预览、工具调用参数或工具返回的文本。工具文本不截断。")
    call_id: str | None
    tool_name: str | None
