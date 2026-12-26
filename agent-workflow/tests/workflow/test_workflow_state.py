"""第 05 题 · 用 DISK-17 练习工作流的单步状态迁移。

在 agent-workflow 目录先运行一个测试，再逐步跑完整组。

    .venv/bin/python -B -m unittest tests.workflow.test_workflow_state.WorkflowStateTests.test_claim -v
    .venv/bin/python -B -m unittest tests.workflow.test_workflow_state -v

使用 assertIs 确认返回的是枚举成员，避免同值的普通字符串也能通过断言。
这些测试直接调用 transition，不需要模型、数据库、网络和真实审批。
"""

import unittest

from agent_workflow.workflow import WorkflowEvent, WorkflowState, transition


class WorkflowStateTests(unittest.TestCase):
    """前五项对应讲义中的入门练习。每个测试都能单独运行。"""

    def test_claim(self):
        """首次执行与修复次数无关。"""
        for left in (0, 1):
            with self.subTest(retries_left=left):
                state = transition(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=left)
                self.assertIs(state, WorkflowState.EXECUTING)

    def test_manual_retry_only_reopens_execution(self):
        # 是否真的能重试还需看步骤和尝试证据。这里仅验证状态机允许的来源。
        for state in WorkflowState:
            with self.subTest(state=state):
                if state in (WorkflowState.EXECUTING, WorkflowState.BLOCKED):
                    self.assertIs(transition(state, WorkflowEvent.MANUAL_RETRY, retries_left=0),
                                  WorkflowState.EXECUTING)
                else:
                    with self.assertRaises(ValueError):
                        transition(state, WorkflowEvent.MANUAL_RETRY, retries_left=1)

    def test_patch_still_needs_verification(self):
        """模型提出了 v1，下一步应由验收器检查它。"""
        state = transition(WorkflowState.EXECUTING, WorkflowEvent.PATCH_READY, retries_left=1)
        self.assertIs(state, WorkflowState.VERIFYING)

    def test_repair_budget(self):
        """同一次测试失败，剩余修复次数决定能否再生成候选。"""
        cases = [
            (1, WorkflowState.EXECUTING),
            (0, WorkflowState.BLOCKED),
            (2, WorkflowState.EXECUTING),
        ]
        for left, expected in cases:
            with self.subTest(retries_left=left):
                state = transition(WorkflowState.VERIFYING, WorkflowEvent.TEST_FAILED, retries_left=left)
                self.assertIs(state, expected)

    def test_timeout_cannot_restart_delivery(self):
        """创建请求可能已生效。重复收到批准也不能回到交付步骤。"""
        state = transition(WorkflowState.DELIVERING, WorkflowEvent.WRITE_UNCERTAIN, retries_left=1)
        self.assertIs(state, WorkflowState.UNKNOWN)
        with self.assertRaises(ValueError):
            transition(state, WorkflowEvent.APPROVED, retries_left=1)

    def test_ready_cannot_be_reclaimed(self):
        """上一轮已经核对到草稿，迟到的领取事件不能把工单重新激活。"""
        with self.assertRaises(ValueError):
            transition(WorkflowState.READY, WorkflowEvent.CLAIMED, retries_left=1)

    def test_delivery_without_repairs(self):
        """用枚举串起正常交付。修复次数为零仍可以验收、审批和确认草稿。"""
        state = transition(WorkflowState.VERIFYING, WorkflowEvent.VERIFIED, retries_left=0)
        self.assertIs(state, WorkflowState.WAITING_APPROVAL)
        state = transition(state, WorkflowEvent.APPROVED, retries_left=0)
        self.assertIs(state, WorkflowState.DELIVERING)
        state = transition(state, WorkflowEvent.REMOTE_CONFIRMED, retries_left=0)
        self.assertIs(state, WorkflowState.READY)

    def test_missing_candidate_blocks_execution(self):
        """没有可验收的候选，等待人工处理，即使还有修复次数。"""
        state = transition(WorkflowState.EXECUTING, WorkflowEvent.EXECUTION_BLOCKED, retries_left=1)
        self.assertIs(state, WorkflowState.BLOCKED)

    def test_rejected_approval_cancels_task(self):
        """审批人拒绝交付。取消后到达的批准不得使原任务继续。"""
        state = transition(WorkflowState.WAITING_APPROVAL, WorkflowEvent.REJECTED, retries_left=1)
        self.assertIs(state, WorkflowState.CANCELLED)
        with self.assertRaises(ValueError):
            transition(state, WorkflowEvent.APPROVED, retries_left=1)

    def test_remote_confirmation_resolves_unknown(self):
        """超时后查到了原草稿，通过核对就能完成任务。"""
        state = transition(WorkflowState.UNKNOWN, WorkflowEvent.REMOTE_CONFIRMED, retries_left=0)
        self.assertIs(state, WorkflowState.READY)

    def test_reconciliation_failure_requires_human(self):
        """远端版本冲突或核对耗尽时暂停，修复预算不能用来重发写请求。"""
        state = transition(WorkflowState.UNKNOWN, WorkflowEvent.RECONCILIATION_FAILED, retries_left=2)
        self.assertIs(state, WorkflowState.BLOCKED)

    def test_cannot_skip_required_steps(self):
        """事件名本身合法，但顺序错误。每个例子都应明确拒绝。"""
        cases = [
            (WorkflowState.PENDING, WorkflowEvent.PATCH_READY),  # 尚未领取就提交候选
            (WorkflowState.EXECUTING, WorkflowEvent.VERIFIED),  # 没有候选就宣称验收通过
            (WorkflowState.VERIFYING, WorkflowEvent.APPROVED),  # 验收尚未通过就批准
            (WorkflowState.WAITING_APPROVAL, WorkflowEvent.REMOTE_CONFIRMED),  # 未授权就交付
            (WorkflowState.BLOCKED, WorkflowEvent.CLAIMED),  # 等待人工时试图自动恢复
            (WorkflowState.EXECUTING, WorkflowEvent.TEST_FAILED),  # 尚未进入验收阶段
        ]
        for state, event in cases:
            with self.subTest(state=state, event=event), self.assertRaises(ValueError):
                transition(state, event, retries_left=1)

    def test_unknown_state_or_event(self):
        """从外部文本恢复枚举时就能发现拼写错误，不能用 UNKNOWN 兜底。"""
        with self.assertRaises(ValueError):
            WorkflowState("TYPO")
        with self.assertRaises(ValueError):
            WorkflowEvent("TYPO")

    def test_rejects_raw_strings(self):
        """StrEnum 和同值字符串比较相等，业务层仍应拒绝未转换的输入。"""
        with self.assertRaisesRegex(ValueError, "WorkflowState"):
            transition("PENDING", WorkflowEvent.CLAIMED, retries_left=1)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "WorkflowEvent"):
            transition(WorkflowState.PENDING, "CLAIMED", retries_left=1)  # type: ignore[arg-type]

    def test_negative_budget_is_invalid(self):
        """负数是输入错误。即使该事件不消耗修复次数，也要拒绝。"""
        for state, event in [
            (WorkflowState.PENDING, WorkflowEvent.CLAIMED),
            (WorkflowState.VERIFYING, WorkflowEvent.TEST_FAILED),
        ]:
            with self.subTest(state=state, event=event), self.assertRaises(ValueError):
                transition(state, event, retries_left=-1)

    def test_budget_must_be_an_integer(self):
        """布尔值和小数都不能充当剩余次数。"""
        for invalid in (True, 0.5):
            with self.subTest(retries_left=invalid), self.assertRaises(ValueError):
                transition(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=invalid)  # type: ignore[arg-type]

    def test_same_input_does_not_consume_budget(self):
        """纯函数可以重复推演同一个事件，保存时才由调用方扣减次数。"""
        for _ in range(2):
            state = transition(WorkflowState.VERIFYING, WorkflowEvent.TEST_FAILED, retries_left=1)
            self.assertIs(state, WorkflowState.EXECUTING)


if __name__ == "__main__":
    unittest.main()
