"""第 05 题 · 工作流状态机。练习说明见 docs/python-agent/02-workflow.md。

engine.run() 负责一次用户提问，期间模型可以请求多次工具调用。
工作流负责整张工单。例如模型给出 Answer 时，候选修改可能还没有通过测试。
外层程序先核对候选、报告或审批记录，再把已确认的事实作为事件交给 transition。

读图时看箭头两端的状态和箭头上的事件。每个箭头代表一次 transition 调用。

    当前状态              已确认的事件             下一状态
    PENDING          -- CLAIMED ----------> EXECUTING
    EXECUTING        -- CODE_READY -------> EXECUTING（下一步写测试）
    EXECUTING        -- PATCH_READY ------> VERIFYING（测试或修复提交）
    VERIFYING        -- VERIFIED ---------> DELIVERING
    DELIVERING       -- REMOTE_CONFIRMED -> READY

例如，工单进入 VERIFYING 后要等待验收结果。验收通过才能走上图的 VERIFIED
路径，验收失败则由 TEST_FAILED 和剩余修复次数决定是回到 EXECUTING 还是进入 BLOCKED。

transition 只计算下一状态。调用方负责核对事件、保存新状态并安排后续工作。
一次调用不会自动跑完整张图，也不会启动 Worker 或调用 engine.run()。
"""

from enum import StrEnum


class WorkflowState(StrEnum):
    """任务现在处于哪个阶段。

    WorkflowRun.status 保存这个值。新的自动流程从 VERIFYING 直接进入 DELIVERING。
    WAITING_APPROVAL 仅供独立的人工审批练习使用。

    StrEnum 是 Python 3.11 提供的字符串枚举。每个成员都有一个固定的字符串值，
    例如 WorkflowState.PENDING.value 是 "PENDING"。从数据库读取时用
    WorkflowState(row["status"]) 还原枚举，交给 transition 后始终使用枚举。
    UNKNOWN 有明确的业务含义，不能用它代替拼错或无法识别的状态名。
    """

    PENDING = "PENDING"  # 工单已登记，等待执行者领取。
    EXECUTING = "EXECUTING"  # 正在生成或修复候选，可以在这个阶段调用 engine.run()。
    VERIFYING = "VERIFYING"  # 已有候选，正在独立核对测试报告和变更范围。
    WAITING_APPROVAL = "WAITING_APPROVAL"  # 验收已通过，等待对当前候选版本的授权。
    DELIVERING = "DELIVERING"  # 已获授权，正在处理草稿 PR 的交付。

    # 请求可能已在远端生效。恢复时先核对原操作，避免重复创建草稿。
    UNKNOWN = "UNKNOWN"
    # 遇到无法自动处理的问题，保留现场。人工动作需要先在事务中复核失败原因。
    BLOCKED = "BLOCKED"

    READY = "READY"  # 终态。已核对草稿，可以交给人评审，尚未合并。
    CANCELLED = "CANCELLED"  # 终态。审批被拒绝，停止本次任务。


class WorkflowEvent(StrEnum):
    """调用方刚刚确认了什么事实。

    例如 APPROVED 表示审批人已经同意交付。模型在回答里写出 "APPROVED"
    并不能证明这一点，调用方要先核对真实的审批记录和候选版本。
    即使事件本身有效，仍要看当前状态是否允许接收它，防止迟到的审批重启已取消的任务。
    """

    # 仅首次从 PENDING 领取任务时提交 CLAIMED。接管过期步骤、领取修复步骤都不重复提交。
    CLAIMED = "CLAIMED"  # 执行者已取得本次任务的执行权。
    # 执行器检查实际产物后，再报告本轮是否有可验收的候选修改。
    CODE_READY = "CODE_READY"  # 开发提交已生成，下一步在独立目录编写测试。
    STAGE_FAILED = "STAGE_FAILED"  # 非模型步骤已无可自动推进的路径。
    PATCH_READY = "PATCH_READY"  # 已找到可供验收的候选修改。
    EXECUTION_BLOCKED = "EXECUTION_BLOCKED"  # 缺少候选或执行受阻，需要人工处理。
    MANUAL_RETRY = "MANUAL_RETRY"  # 已核实可安全重做，提交人确认重新排队。
    REVERIFY = "REVERIFY"  # 提交人要求用原候选再做一次独立验收，不重做开发。

    # 由独立验收器确认报告，模型不能给自己的提交授权。
    TEST_FAILED = "TEST_FAILED"  # 测试已执行，确认候选存在需要修复的问题。
    VERIFIED = "VERIFIED"  # 当前候选通过了约定的独立验收。
    APPROVED = "APPROVED"  # 有权审批的人同意交付当前候选。
    REJECTED = "REJECTED"  # 审批人拒绝本次交付。

    # 交付阶段必须区分“没有收到响应”和“已经核对到结果”。
    WRITE_UNCERTAIN = "WRITE_UNCERTAIN"  # 写请求已发出，结果未知，例如响应丢失。
    REMOTE_CONFIRMED = "REMOTE_CONFIRMED"  # 已确认远端草稿与目标仓库、分支及候选版本匹配。
    # 发现版本冲突，或核对次数已经耗尽。一次临时查询超时不等于核对耗尽。
    RECONCILIATION_FAILED = "RECONCILIATION_FAILED"


# 这张表把两个枚举关联起来。字典的键是 (当前状态, 事件) 组成的元组，值是下一状态。
# 不能简单地把一个事件绑定到一个状态，因为两者是多对多关系。
#   同一状态可以接收不同事件，例如 WAITING_APPROVAL 可以收到 APPROVED 或 REJECTED。
#   同一事件可以来自不同状态，例如立即确认交付和超时后核对成功都产生 REMOTE_CONFIRMED。
# 表中只列结果固定的组合。VERIFYING + TEST_FAILED 还要看修复次数，在函数里单独处理。
_TRANSITIONS: dict[tuple[WorkflowState, WorkflowEvent], WorkflowState] = {
    # 首次领取不消耗修复次数，执行完成后必须先验证候选。
    (WorkflowState.PENDING, WorkflowEvent.CLAIMED): WorkflowState.EXECUTING,
    (WorkflowState.EXECUTING, WorkflowEvent.PATCH_READY): WorkflowState.VERIFYING,
    (WorkflowState.EXECUTING, WorkflowEvent.EXECUTION_BLOCKED): WorkflowState.BLOCKED,
    # 人工重试只重新开放原 EXECUTE 步骤。旧版暂停的工单仍在 EXECUTING，
    # 两条路径都要由存储层先核实失败凭据，不能仅根据工单阶段决定是否重做。
    (WorkflowState.BLOCKED, WorkflowEvent.MANUAL_RETRY): WorkflowState.EXECUTING,
    (WorkflowState.BLOCKED, WorkflowEvent.REVERIFY): WorkflowState.VERIFYING,
    (WorkflowState.EXECUTING, WorkflowEvent.MANUAL_RETRY): WorkflowState.EXECUTING,
    # 自动任务以独立通过报告作为创建草稿的依据，不在队列中等待审批。
    (WorkflowState.EXECUTING, WorkflowEvent.CODE_READY): WorkflowState.EXECUTING,
    (WorkflowState.VERIFYING, WorkflowEvent.VERIFIED): WorkflowState.DELIVERING,
    (WorkflowState.VERIFYING, WorkflowEvent.STAGE_FAILED): WorkflowState.BLOCKED,
    (WorkflowState.DELIVERING, WorkflowEvent.STAGE_FAILED): WorkflowState.BLOCKED,
    (WorkflowState.WAITING_APPROVAL, WorkflowEvent.APPROVED): WorkflowState.DELIVERING,
    (WorkflowState.WAITING_APPROVAL, WorkflowEvent.REJECTED): WorkflowState.CANCELLED,
    # 交付时直接确认草稿就进入 READY。请求超时则进入 UNKNOWN，避免重复创建草稿。
    (WorkflowState.DELIVERING, WorkflowEvent.WRITE_UNCERTAIN): WorkflowState.UNKNOWN,
    (WorkflowState.DELIVERING, WorkflowEvent.REMOTE_CONFIRMED): WorkflowState.READY,
    # UNKNOWN 只允许核对原操作。核对成功可进入 READY，冲突或核对次数耗尽则暂停。
    (WorkflowState.UNKNOWN, WorkflowEvent.REMOTE_CONFIRMED): WorkflowState.READY,
    (WorkflowState.UNKNOWN, WorkflowEvent.RECONCILIATION_FAILED): WorkflowState.BLOCKED,
}


def transition(
    state: WorkflowState,
    event: WorkflowEvent,
    *,
    retries_left: int,
) -> WorkflowState:
    """根据当前状态和已确认的事件，返回下一状态枚举。每次只走一条边。

    state 是本次处理前的 WorkflowState，event 是触发本次判断的 WorkflowEvent。
    返回的 WorkflowState 可以作为下次调用的 state，此时还需要一个新事件。
    下面模拟先领取工单，再由执行器确认候选已经就绪。

    >>> state = WorkflowState.PENDING
    >>> state = transition(state, WorkflowEvent.CLAIMED, retries_left=0)
    >>> state is WorkflowState.EXECUTING
    True
    >>> state = transition(state, WorkflowEvent.PATCH_READY, retries_left=0)
    >>> state is WorkflowState.VERIFYING
    True

    retries_left 是剩余修复次数。用完后仍可首次领取、验收、审批和交付。
    本函数只做判断。由调用方在保存修复决定的同一事务中扣减次数。
    传入非枚举值、无效预算或当前状态不允许的事件时抛出 ValueError。
    """
    # 1. 校验输入。StrEnum 成员与同值字符串相等，显式检查可防止字符串命中迁移表。
    if not isinstance(state, WorkflowState):
        raise ValueError(f"state 必须是 WorkflowState 枚举，收到 {state!r}")
    if not isinstance(event, WorkflowEvent):
        raise ValueError(f"event 必须是 WorkflowEvent 枚举，收到 {event!r}")
    if type(retries_left) is not int or retries_left < 0:
        raise ValueError("retries_left 必须是非负整数")

    # 2. 处理有条件的迁移。必须同时匹配状态和事件，避免尚未验收就触发修复。
    # 例如还剩 1 次时返回 EXECUTING。调用方在保存这次迁移时把次数扣到 0，
    # 修复后再次提交候选，若下一次验收仍然失败，才会返回 BLOCKED。
    if state is WorkflowState.VERIFYING and event is WorkflowEvent.TEST_FAILED:
        return WorkflowState.EXECUTING if retries_left > 0 else WorkflowState.BLOCKED

    # 3. 处理固定迁移。内层括号把 state 和 event 组成一个键，get 一次取出目标状态。
    # 例如 (PENDING, CLAIMED) 命中 EXECUTING，而 (READY, CLAIMED) 查不到，返回 None。
    next_state = _TRANSITIONS.get((state, event))
    if next_state is None:
        # 非法组合要拒绝并让调用方保留原状态。BLOCKED 专用于规则明确要求暂停的情况。
        raise ValueError(f"状态 {state} 不允许接收事件 {event}")
    return next_state
