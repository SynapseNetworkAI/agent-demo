"""看板的领域数据。字段说明与 sql/schema.sql 一起阅读。

一个冻结对象表示某一时刻的快照。写入成功后重新读取新版本，避免就地修改
旧对象而误以为数据库已经更新。领域对象中的时间均为 Unix 毫秒。
SQLite 用东八区文本存到秒，读回后普通时间为整秒，租约通过额外的尾数保留毫秒。
这个模块只依赖 Python 标准库和现有状态机，不依赖 FastAPI 或 SQLite。
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .state import WorkflowState

# 第一版沿用 agent-web/src/domain.ts 的选项。角色只选择受控配置，不授予权限。
TaskKind = Literal["新功能", "缺陷修复", "优化", "文档", "测试"]
Priority = Literal["高", "中", "低"]
AgentRole = Literal["Code Agent", "Core Agent", "Test Agent", "Docs Agent", "Ops Agent"]


class StepKind(StrEnum):
    """Worker 要做的工作。开发和写测试共用 EXECUTE，独立验收使用 VERIFY。"""

    EXECUTE = "EXECUTE"  # 生成业务提交、补充测试或根据报告修复。同一步可以有多次技术尝试。
    VERIFY = "VERIFY"  # 在独立环境检查指定候选。
    DELIVER = "DELIVER"  # 处理已授权的草稿 PR 写入意图。
    RECONCILE = "RECONCILE"  # 只查询已有操作的远端结果。

    @property
    def running_state(self) -> WorkflowState:
        """领取后必须处于的工单阶段。领取校验、执行分派和最终提交共用这份映射。"""
        return {
            StepKind.EXECUTE: WorkflowState.EXECUTING,
            StepKind.VERIFY: WorkflowState.VERIFYING,
            StepKind.DELIVER: WorkflowState.DELIVERING,
            StepKind.RECONCILE: WorkflowState.UNKNOWN,
        }[self]


class StepPurpose(StrEnum):
    """三种写代码的工作共用 EXECUTE，是否允许改测试由工作区再次检查。"""

    DEVELOP = "DEVELOP"
    WRITE_TESTS = "WRITE_TESTS"
    REPAIR = "REPAIR"


class StepStatus(StrEnum):
    """单步执行进度。例如验收器正常跑完并发现缺陷，步骤成功，报告仍是 FAIL。"""

    PENDING = "PENDING"  # 已入队，等待符合条件的 Worker 领取。
    RUNNING = "RUNNING"  # 已分配租约，判断是否还能提交要再核对持有人、代次和期限。
    SUCCEEDED = "SUCCEEDED"  # 这一步已按预期完成，任务可能还需要验收或交付。
    FAILED = "FAILED"  # 这一步未能正常完成，查看 WorkflowStep.error 了解原因。


class Verdict(StrEnum):
    """只有确定的 PASS 才能自动登记交付。环境不完整时保留证据，别猜测结果。"""

    PASS = "PASS"  # 必测项齐全且通过，可登记草稿 PR 交付。
    FAIL = "FAIL"  # 确认候选存在问题，失败项可用于下一轮修复。
    INCONCLUSIVE = "INCONCLUSIVE"  # 例如测试环境不可用，暂时无法判定候选是否合格。


class Decision(StrEnum):
    """交付授权记录。自动流程用 system:verifier 标记当前提交的独立验收通过。"""

    APPROVE = "APPROVE"  # 允许为已审阅的提交创建草稿 PR。
    REJECT = "REJECT"  # 拒绝交付本次候选，工作流进入取消状态。


class DeliveryStatus(StrEnum):
    """单次交付的状态。远端写入响应丢失时要保留同一个 operation_id。"""

    PENDING = "PENDING"  # 已登记交付意图，等待发送请求。
    SENDING = "SENDING"  # 正在向远端请求创建草稿 PR。
    UNKNOWN = "UNKNOWN"  # 写入可能已经生效，先核对同一个操作，避免重复创建。
    CONFIRMED = "CONFIRMED"  # 已核对远端草稿 PR，提交号与获批版本一致。
    CONFLICT = "CONFLICT"  # 远端事实与交付意图冲突，需要人工核实。


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskSpec:
    """创建时就确定的任务输入。任务表将这些字段直接存成列。

    使用关键字传参，避免把两个字符串传反。repository 和 target_branch
    还需由服务端校验允许范围，不能直接拼接进命令或文件路径。
    """

    title: str  # 看板卡片标题，Worker 构造提问时用作任务名称。
    criteria: str  # 可独立检查的验收条件，例如“剩余 20 GiB 时不告警”。
    kind: TaskKind  # 工单的业务分类，例如缺陷修复。实际分派由 WorkflowStep.kind 决定。
    priority: Priority  # 看板优先级。当前 Worker 按可领取步骤的入队时间排序。
    agent: AgentRole  # 执行任务所选的角色，角色名本身不授予工具权限。
    repository: str  # 完整 Git 地址，运行目录统一由服务端生成。
    target_branch: str  # 草稿 PR 的合入目标，如 main。候选的源分支见 Candidate.source_branch。


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRun(TaskSpec):
    """workflow_runs 一行对应一张任务卡。一次任务可以多次调用 engine.run。"""

    run_id: int  # 看板 Task.id。AG-17 是显示格式，数据库中只存 17。
    session_id: str  # Workflow 自己的追踪编号，不作为 SDK 会话号。
    submitted_by: str  # 由服务端确认的用户身份。
    request_id: str  # 同一提交人重发相同创建请求时复用，避免一键生成两张卡。
    status: WorkflowState  # 整张工单所处的阶段。可在同一阶段内领取多个不同步骤。
    version: int  # 从 1 开始的工单版本，写入前用它判断快照是否已过期。
    retries_left: int  # 验收失败后剩余的修复机会，独立于租约接管次数和模型 max_steps。
    candidate_sha: str | None  # 当前候选的完整提交号。首次生成前为空，修复时可能仍指向旧提交。
    created_at: int  # 工单首次提交时间，重复提交同一请求时保持不变。
    updated_at: int  # 工单最近更新时间，用于看板排序。
    harness_profile: str = "local_v1"  # 入队时固定，修改默认配置不改变已有卡片。
    external_session_id: str | None = None  # 当前 Agent 步骤的 SDK 绑定，切换到测试或修复步骤时清空。


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowStep:
    """workflow_steps 记录一次可领取的工作，主键为 (run_id, step_id)。"""

    run_id: int  # 所属工单编号，不同工单可以拥有相同的 step_id。
    step_id: str  # execute-1 和 execute-2 是两次工作。接管 execute-1 时沿用其编号。
    kind: StepKind  # Worker 根据它选择执行、验收、交付或远端核对。
    status: StepStatus  # 仅描述本步骤的进度，独立于工单阶段和验收结论。
    owner: str | None  # 仅 RUNNING 时记录持有租约的 Worker 标识，其余状态为空。
    epoch: int  # 首次领取从 0 变为 1，接管同一步时加 1，正常续租不增加。
    lease_until: int | None  # 租约截止时间，当前时间达到此值即过期。未持有租约时为空。
    turn_id: str | None  # EXECUTE 关联的已保存轮次，配合已绑定的 external_session_id 核对执行凭据。无轮次时为空。
    error: str | None  # 可展示的失败或暂停原因，需脱敏。正常完成时可为空。
    created_at: int  # 步骤首次入队时间，同一步被接管后仍保留。
    updated_at: int  # 本步骤最近变更时间，例如领取或提交执行结果的时刻。
    max_attempts: int = 3  # 单步技术尝试上限，含首次。与任务的 retries_left 分开计算。
    purpose: StepPurpose | None = None  # 开发、编写测试、修复属于 Agent 步骤，其他步骤留空。
    next_retry_at: int | None = None  # 最早可再次领取的毫秒时刻。落库前向上取整到秒。


class Granularity(StrEnum):
    """执行一次 session.run 可以产生多次模型请求，也可能只拿到一条合计。"""

    CALL = "CALL"  # 每个独立模型响应一条。工具调用次数不等于模型调用次数。
    TURN = "TURN"  # 整个 SDK 输入最多一条。不能再把同一输入的逐次明细加进来。


class AttemptStatus(StrEnum):
    """单次 SDK 调用的证据状态，独立于 WorkflowStep 和整张任务卡的状态。"""

    STARTED = "STARTED"  # 已登记调用意图；不能证明 SDK 收到了任务。
    COMPLETED = "COMPLETED"  # 已确认 SDK 回执；候选提交仍需独立核实。
    FAILED = "FAILED"  # 有明确失败证据，只有 retryable 为真才可能重发。
    UNKNOWN = "UNKNOWN"  # 结果不明，恢复时先查 SDK 和工作区，禁止盲目重发。


class AttemptErrorCode(StrEnum):
    """按失败发生的位置分类。不能仅根据某个异常类型断言外部没有副作用。"""

    BEFORE_INPUT = "BEFORE_INPUT"  # 已证实业务输入没有发出。
    PERMISSION_DENIED = "PERMISSION_DENIED"  # 权限不满足，重复发送不会修复配置。
    SDK_REJECTED = "SDK_REJECTED"  # SDK 明确拒绝本次任务，需要区分永久与暂时错误。
    TIMEOUT = "TIMEOUT"  # 发送后等待超时，可能已执行。
    DISCONNECTED = "DISCONNECTED"  # 连接中断，缺少可信回执。
    INVALID_RECEIPT = "INVALID_RECEIPT"  # 会话不匹配、结果缺失等。
    INTERRUPTED = "INTERRUPTED"  # 重启后只能找到未确认的意图。


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptFailure:
    """适配器提供的脱敏失败证据。UNKNOWN 和可安全重试的 FAILED 必须分开。"""

    status: AttemptStatus  # 仅允许 FAILED 或 UNKNOWN，调用方不可伪造成功。
    error_code: AttemptErrorCode  # 机器可读分类，禁止从展示文案解析是否重试。
    error_message: str  # 仅限脱敏短句，不存原始异常或响应体。
    retryable: bool = False  # 只有确定未产生不可重复副作用才设为 True。
    finish_reason: str | None = None  # SDK 提供的结束原因，未收到时为空。
    result_ref: str | None = None  # 可供恢复核查的受控引用。

    def validate(self) -> None:
        """异常展示和日志写入共用同一组约束。适配器负责提供脱敏文案和可靠证据。"""
        if self.status is not AttemptStatus.FAILED and self.status is not AttemptStatus.UNKNOWN:
            raise ValueError("只能登记已确认失败或结果未知的尝试")
        if not isinstance(self.error_code, AttemptErrorCode) or not isinstance(self.retryable, bool):
            raise ValueError("失败需要明确的错误分类和布尔型重试标记")
        message = self.error_message
        if not isinstance(message, str) or not message.strip() or len(message) > 500:
            raise ValueError("失败原因须为 1 到 500 字的脱敏说明")
        # 即便还有预算，失联、超时或权限不足本身也不能授权重放。
        safe_codes = (AttemptErrorCode.BEFORE_INPUT, AttemptErrorCode.SDK_REJECTED)
        if self.retryable and (self.status is not AttemptStatus.FAILED or self.error_code not in safe_codes):
            raise ValueError("只有业务输入未发出或 SDK 明确拒绝且可安全重做时才能重试")


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnReference:
    """只读消息所需的关联键。由服务端从已确认的执行记录中取得。"""

    session_id: str         # 工单会话，限定 DeepSeek 归档目录。
    step_id: str            # 用于校验当时执行的工作区。
    epoch: int              # 原执行代次。接管后仍从原执行的会话读取。
    turn_id: str            # 前端使用的轮次编号，自研 SDK 也按它查询。
    harness_profile: str    # 执行时的配置，不能改用当前默认配置。
    sdk_session_id: str     # 每个步骤可使用不同的 SDK 会话。
    external_turn: int | None  # DeepSeek 同一 SDK 会话内的轮次序号。


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentAttempt:
    """workflow_agent_turns 的一行。按任务、步骤和登记代次定位，时间对外用毫秒。"""

    run_id: int  # 工作流工单。
    step_id: str  # 逻辑步骤，技术重试不另建步骤。
    epoch: int  # 登记时的代次，采纳旧结果也不改写。
    invocation_id: str  # 发出输入前分配的追踪号，成功与失败分支均沿用。
    attempt_no: int  # 实际登记序号，从 1 开始，不随单纯接管递增。
    status: AttemptStatus  # 本次调用的可信状态。
    harness_profile: str  # 历史配置快照，避免不同 SDK 共用句柄。
    worker_id: str | None  # 发起调用的 Worker，旧数据可能缺失。
    sdk_session_id: str | None  # SDK 会话编号，未成功时不能直接绑定到工单。
    turn_id: str | None  # 已确认的本地轮次号。
    external_turn: int | None  # SDK 会话内的外部序号。
    prompt_chars: int  # 输入字符数。
    answer_chars: int | None  # 成功后记录的回答字符数。
    started_at: int  # 调用登记时间。
    completed_at: int | None  # 最近一次结论的时间，含结果不确定。
    error_code: AttemptErrorCode | None  # 失败分类。
    error_message: str | None  # 已脱敏的原因。
    retryable: bool  # 安全重试的必要条件，另需核对预算和退避时间。
    finish_reason: str | None  # SDK 结束原因。
    result_ref: str | None  # 可核验的结果引用。
    adopted_epoch: int | None  # 由哪一代持有人采纳了旧成功结果。
    usage_granularity: Granularity | None = None  # 用量采集方式，与执行成功与否无关。
    expected_usage_count: int | None = None  # 应有明细数。未知时保留空值，不能推断为免费。


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    """workflow_candidates 记录受控工作区实际生成的候选，每次修复保留旧版本。"""

    run_id: int  # 产出此提交的工单编号，与 candidate_sha 一起定位候选。
    candidate_sha: str  # 完整的 Git 提交号，验收、审批和交付都绑定该值，不能用展示用的缩写。
    step_id: str  # 产出候选的 EXECUTE 步骤编号，验收时仍指向该执行步骤。
    source_branch: str  # 候选所在的源分支，如 agent/17，提交 PR 时由此分支发起。
    diff_ref: str  # 由服务端解析的差异引用，详情接口只返回允许查看的内容。
    created_at: int  # 该候选登记到工作流的时间。

    @property
    def result_ref(self) -> str:
        """用不可变的完整提交号标识产物。分支可以移动，模型回答和展示用短 SHA 都不能作证。"""
        return f"git:{self.candidate_sha}"

    def validate(self, run_id: int, step_id: str) -> None:
        """首次确认、接管复查和最终入库使用相同的归属与格式约束。真实性由工作区读取器核实。"""
        if self.run_id != run_id or self.step_id != step_id:
            raise ValueError("候选不属于当前任务和执行步骤")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", self.candidate_sha):
            raise ValueError("候选需要完整的 Git 提交号")
        if not self.source_branch.strip() or not self.diff_ref.strip():
            raise ValueError("候选必须包含源分支和差异引用")


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckResult:
    """一项确定的检查结果。多项一起编码为 checks_json 数组，便于看板逐条显示。"""

    label: str  # 检查项说明，修复提问只引用当前报告中未通过的项。
    passed: bool  # 这一项是否通过，整份报告的结论另见 VerificationReport.verdict。


@dataclass(frozen=True, slots=True, kw_only=True)
class VerificationReport:
    """workflow_reports 的验收证据。只有必测项齐全且全部通过才能判定 PASS。"""

    report_id: str  # 本次验收的唯一编号，对同一提交复测会产生新报告。
    run_id: int  # 报告所属工单，防止引用其他任务对同一提交的检查结果。
    candidate_sha: str  # 验收器实际检查的完整提交号，修复后的新提交需要重新验证。
    verdict: Verdict  # 综合结论，明确区分通过、确认失败和证据不足。
    checks: tuple[CheckResult, ...]  # 逐项检查结果，由仓储与 checks_json 数组互转。
    evidence_ref: str  # 原始测试报告的受控引用。
    created_at: int  # 报告生成时间，审批前用于查找当前候选最近的一份报告。


@dataclass(frozen=True, slots=True, kw_only=True)
class Approval:
    """workflow_approvals 记录针对一份通过报告的最终决定，包括人工拒绝。"""

    run_id: int  # 人工决定所属的工单编号。
    candidate_sha: str  # 审批人审阅的完整提交号，决定只对这个版本有效。
    report_id: str  # 作出决定时查看的通过报告，后续复测不改变这份审批依据。
    request_id: str  # 同一次审批重发时沿用的请求编号，在工单内去重。
    reviewer: str  # 从服务端身份上下文取得，不能由表单冒充。
    decision: Decision  # 人工批准或拒绝。即使测试通过，审批人仍可拒绝交付。
    comment: str | None  # 可选的补充意见或拒绝理由。
    created_at: int  # 本次人工决定的记录时间。
    report_verdict: Literal["PASS"] = "PASS"  # 配合复合外键，禁止使用未通过的报告。


@dataclass(frozen=True, slots=True, kw_only=True)
class DeliveryOperation:
    """workflow_operations 保留写入意图和核对结果，UNKNOWN 时不生成第二个操作。"""

    operation_id: str  # 一次交付的唯一标识，超时后用同一编号核对远端结果。
    run_id: int  # 交付所属工单，由此取得目标仓库和目标分支。
    candidate_sha: str  # 已获批准、准备交付的完整提交号。
    status: DeliveryStatus  # 本次远端操作的进度，结果未知时需先核对再决定后续动作。
    pr_number: int | None  # 目标仓库中的草稿 PR 编号，尚未取得时可为空。
    pr_url: str | None  # 远端草稿 PR 的访问链接，确认交付时必须提供。
    remote_sha: str | None  # 远端实读的 head。确认前还要核对目标仓库、分支和草稿属性。
    created_at: int  # 首次登记交付意图的时间。
    updated_at: int  # 最近一次更新交付记录的时间，例如写回远端核对结果。
    decision: Literal["APPROVE"] = "APPROVE"  # 只允许关联已经批准的候选。


@dataclass(frozen=True, slots=True, kw_only=True)
class OutboxEvent:
    """workflow_outbox 的持久事件。看板按 seq 增量拉取，消费者按 event_id 去重。"""

    event_id: str  # 全局事件编号，重复收到同一事件时用于消费去重。
    run_id: int  # 时间线所属工单编号。
    seq: int  # 每个任务从 1 递增，与 Session 内 position 没有对应关系。
    event_type: str  # 既有 WorkflowEvent，也有 SUBMITTED 等无需迁移的通知。
    run_version: int  # 事件发生时的工单版本，和时间线游标 seq 独立变化。
    request_id: str | None  # 触发事件的用户命令编号，Worker 内部事件可为空。
    detail: str  # 可公开的简要说明，原始模型请求留在会话内部。
    created_at: int  # 业务变更和事件一起写入的时间，待投递队列据此排序。
    dispatched_at: int | None  # 投递成功才填写，仍保留该行供时间线查询。
