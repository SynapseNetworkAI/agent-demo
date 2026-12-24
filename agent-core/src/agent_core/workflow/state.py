"""第 05 题 · 工作流状态机。练习说明见 docs/python-agent/02-workflow.md。

engine.run() 负责一次用户提问，期间模型可以请求多次工具调用。
工作流负责整张工单。例如模型给出 Answer 时，候选修改可能还没有通过测试。
外层程序先核对候选、报告或审批记录，再把已确认的事实作为事件交给 transition。

这道题只需要手写文件末尾的 transition。领取任务、保存进度和调用外部服务
属于调用方的职责，后续练习再接入。这里不持有某个任务的当前状态。
"""

from enum import StrEnum


class WorkflowState(StrEnum):
    """任务现在处于哪个阶段。

    StrEnum 是 Python 3.11 提供的字符串枚举。每个成员都有一个固定的字符串值，
    例如 WorkflowState.PENDING.value 是 "PENDING"。调用方也可以直接传字符串。
    UNKNOWN 有明确的业务含义，不能用它代替拼错或无法识别的状态名。
    """

    PENDING = "PENDING"  # 工单已登记，等待执行者领取。
    EXECUTING = "EXECUTING"  # 正在生成或修复候选，可以在这个阶段调用 engine.run()。
    VERIFYING = "VERIFYING"  # 已有候选，正在独立核对测试报告和变更范围。
    WAITING_APPROVAL = "WAITING_APPROVAL"  # 验收已通过，等待对当前候选版本的授权。
    DELIVERING = "DELIVERING"  # 已获授权，正在处理草稿 PR 的交付。

    # 请求可能已在远端生效。恢复时先核对原操作，避免重复创建草稿。
    UNKNOWN = "UNKNOWN"
    # 遇到无法自动处理的问题，保留现场等待人工介入。第 05 题没有自动恢复事件。
    BLOCKED = "BLOCKED"

    READY = "READY"  # 终态。已核对草稿，可以交给人评审，尚未合并。
    CANCELLED = "CANCELLED"  # 终态。审批被拒绝，停止本次任务。


class WorkflowEvent(StrEnum):
    """调用方刚刚确认了什么事实。

    事件描述已经发生的事。模型在回答里写出 "APPROVED" 不代表有人批准，
    调用方必须先核对真实的审批记录和候选版本。这个函数只接收核对后的事件。
    """

    # 执行阶段的事件由工作流执行器产生。
    CLAIMED = "CLAIMED"  # 执行者已取得本次任务的执行权。
    PATCH_READY = "PATCH_READY"  # 已找到可供验收的候选修改。
    EXECUTION_BLOCKED = "EXECUTION_BLOCKED"  # 缺少候选或执行受阻，需要人工处理。

    # 验收和审批分别由独立验收器、审批组件确认，不能跳过其中任何一个环节。
    TEST_FAILED = "TEST_FAILED"  # 测试已执行，确认候选存在需要修复的问题。
    VERIFIED = "VERIFIED"  # 当前候选通过了约定的独立验收。
    APPROVED = "APPROVED"  # 有权审批的人同意交付当前候选。
    REJECTED = "REJECTED"  # 审批人拒绝本次交付。

    # 交付阶段必须区分“没有收到响应”和“已经核对到结果”。
    WRITE_UNCERTAIN = "WRITE_UNCERTAIN"  # 写请求已发出，结果未知，例如响应丢失。
    REMOTE_CONFIRMED = "REMOTE_CONFIRMED"  # 已确认远端草稿与目标仓库、分支及候选版本匹配。
    # 发现版本冲突，或核对次数已经耗尽。一次临时查询超时不等于核对耗尽。
    RECONCILIATION_FAILED = "RECONCILIATION_FAILED"


def transition(state: str, event: str, *, retries_left: int) -> str:
    """根据当前状态和一个事件，返回迁移后的状态。每次调用只走状态图中的一条边。

    参数
        state 是当前状态名，取值见 WorkflowState。
        event 是一个已确认的事件名，取值见 WorkflowEvent。
        retries_left 是还可以修复候选的次数，必须按关键字传入。0 表示用完，
        仍可正常验收或交付。它与模型决策步数、网络重试和远端核对次数相互独立。

    返回
        一个状态字符串。调用方负责保存它。即使收到同一组参数多次，返回结果
        也应一致。需要消耗修复次数时，由调用方在提交状态变更的事务中扣减。

    异常
        未知状态、未知事件、负数预算，或当前状态不允许接收该事件时抛出
        ValueError。合法进入 BLOCKED 和收到非法事件是两种不同的情况。

    练习
        从 tests/test_workflow_state.py 的 test_claim 开始。对照第二天的状态图，
        再考虑修复预算、人工审批和响应丢失。这里不读写数据库、不调用模型或工具。
    """
    raise NotImplementedError("第 05 题：请手写 transition()，先运行 test_claim")
