"""第 05 题 · 用 DISK-17 练习工作流的单步状态迁移。

在 agent-core 目录先运行一个测试，再逐步跑完整组。

    .venv/bin/python -B -m unittest tests.test_workflow_state.WorkflowStateTests.test_claim -v
    .venv/bin/python -B -m unittest tests.test_workflow_state -v

这些是 transition 的目标行为。骨架阶段会看到 NotImplementedError。
不需要模型、数据库、网络和真实审批，也不替换待手写的 transition。
"""

import unittest

from agent_core.workflow import WorkflowEvent, WorkflowState
from agent_core.workflow.state import transition


class WorkflowStateTests(unittest.TestCase):
    """前五项对应讲义中的入门练习。每个测试都能单独运行。"""

    def test_claim(self):
        """第一步。工单被领取，执行器可以开始处理问题。"""
        self.assertEqual(transition("PENDING", "CLAIMED", retries_left=1), "EXECUTING")

    def test_patch_still_needs_verification(self):
        """模型提出了 v1，下一步应由验收器检查它。"""
        self.assertEqual(transition("EXECUTING", "PATCH_READY", retries_left=1), "VERIFYING")

    def test_repair_budget(self):
        """同一次测试失败，剩余修复次数决定能否再生成候选。"""
        for left, expected in [(1, "EXECUTING"), (0, "BLOCKED"), (2, "EXECUTING")]:
            with self.subTest(retries_left=left):
                self.assertEqual(transition("VERIFYING", "TEST_FAILED", retries_left=left), expected)

    def test_timeout_cannot_restart_delivery(self):
        """创建请求可能已生效。重复收到批准也不能回到交付步骤。"""
        state = transition("DELIVERING", "WRITE_UNCERTAIN", retries_left=1)
        self.assertEqual(state, "UNKNOWN")
        with self.assertRaises(ValueError):
            transition(state, "APPROVED", retries_left=1)

    def test_ready_cannot_be_reclaimed(self):
        """上一轮已经核对到草稿，迟到的领取事件不能把工单重新激活。"""
        with self.assertRaises(ValueError):
            transition("READY", "CLAIMED", retries_left=1)

    def test_delivery_without_repairs(self):
        """用枚举串起正常交付。修复次数为零仍可以验收、审批和确认草稿。"""
        state = transition(WorkflowState.VERIFYING, WorkflowEvent.VERIFIED, retries_left=0)
        self.assertEqual(state, "WAITING_APPROVAL")
        state = transition(state, WorkflowEvent.APPROVED, retries_left=0)
        self.assertEqual(state, "DELIVERING")
        state = transition(state, WorkflowEvent.REMOTE_CONFIRMED, retries_left=0)
        self.assertEqual(state, "READY")

    def test_missing_candidate_blocks_execution(self):
        """没有可验收的候选，等待人工处理，即使还有修复次数。"""
        self.assertEqual(transition("EXECUTING", "EXECUTION_BLOCKED", retries_left=1), "BLOCKED")

    def test_rejected_approval_cancels_task(self):
        """审批人拒绝交付。取消后到达的批准不得使原任务继续。"""
        state = transition("WAITING_APPROVAL", "REJECTED", retries_left=1)
        self.assertEqual(state, "CANCELLED")
        with self.assertRaises(ValueError):
            transition(state, "APPROVED", retries_left=1)

    def test_remote_confirmation_resolves_unknown(self):
        """超时后查到了原草稿，通过核对就能完成任务。"""
        self.assertEqual(transition("UNKNOWN", "REMOTE_CONFIRMED", retries_left=0), "READY")

    def test_reconciliation_failure_requires_human(self):
        """远端版本冲突或核对耗尽时暂停，修复预算不能用来重发写请求。"""
        self.assertEqual(transition("UNKNOWN", "RECONCILIATION_FAILED", retries_left=2), "BLOCKED")

    def test_cannot_skip_required_steps(self):
        """事件名本身合法，但顺序错误。每个例子都应明确拒绝。"""
        cases = [
            ("PENDING", "PATCH_READY"),              # 尚未领取就提交候选
            ("EXECUTING", "VERIFIED"),              # 没有候选就宣称验收通过
            ("VERIFYING", "APPROVED"),              # 验收尚未通过就批准
            ("WAITING_APPROVAL", "REMOTE_CONFIRMED"),  # 尚未授权就宣布交付
            ("BLOCKED", "CLAIMED"),                 # 等待人工时试图自动恢复
        ]
        for state, event in cases:
            with self.subTest(state=state, event=event), self.assertRaises(ValueError):
                transition(state, event, retries_left=1)

    def test_unknown_state_or_event(self):
        """拼错的状态不能被当作结果未知，拼错的事件也不能被静默忽略。"""
        for state, event in [("TYPO", "CLAIMED"), ("PENDING", "TYPO")]:
            with self.subTest(state=state, event=event), self.assertRaises(ValueError):
                transition(state, event, retries_left=1)

    def test_negative_budget_is_invalid(self):
        """负数是输入错误。即使该事件不消耗修复次数，也要拒绝。"""
        for state, event in [("PENDING", "CLAIMED"), ("VERIFYING", "TEST_FAILED")]:
            with self.subTest(state=state, event=event), self.assertRaises(ValueError):
                transition(state, event, retries_left=-1)

    def test_same_input_does_not_consume_budget(self):
        """纯函数可以重复推演同一个事件，保存时才由调用方扣减次数。"""
        for _ in range(2):
            self.assertEqual(transition("VERIFYING", "TEST_FAILED", retries_left=1), "EXECUTING")


if __name__ == "__main__":
    unittest.main()
