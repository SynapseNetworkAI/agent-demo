"""用临时 SQLite 库还原 Worker 中断时留下的记录，单独验证接管动作。"""

from dataclasses import replace

from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus, StepStatus
from agent_workflow.workflow.domain.recovery import RecoveryAction, RecoveryManager
from tests.workflow.test_execution_journal import JournalFixture


class RecoveryManagerTests(JournalFixture):
    def take_over(self):
        # A 的租约恰好到期。B 获得新票据，只说明它能处理这个步骤。
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        self.assertEqual(ticket.epoch, 2)
        return self.journal.latest(self.run_id, self.step.step_id)

    def test_crash_before_begin_still_allows_first_execution(self):
        """前任在登记输入前退出，没有历史尝试时允许接管者首次执行。"""
        # 本例保证所有 SDK 输入都先登记。A 在 begin 之前退出，B 仍是首次执行。
        latest = self.take_over()
        self.assertIsNone(latest)
        self.assertIs(RecoveryManager().decide(latest, max_attempts=1), RecoveryAction.EXECUTE)

    def test_crash_after_begin_cannot_authorize_resending(self):
        """前任已经登记但未确认输入结果时，接管者不能假定业务请求没有发出。"""
        # A 没来得及调用 record_failure。外部工具可能已经写入，不能凭剩余次数重发。
        self.begin()
        latest = self.take_over()
        self.assertIs(latest.status, AttemptStatus.STARTED)
        self.assertIs(RecoveryManager().decide(latest, max_attempts=3), RecoveryAction.PAUSE)

    def test_crash_between_complete_and_finish_requires_verified_result(self):
        """成功回执写入后、步骤完成前进程退出，只有独立核实产物后才能恢复原结果。"""
        invocation = self.begin()
        self.complete(invocation)
        latest = self.take_over()
        decide = RecoveryManager().decide
        # 当前 complete 还没有保存受控结果引用。即使调用方误传 True，也不能直接采纳。
        self.assertIsNone(latest.result_ref)
        self.assertIs(decide(latest, max_attempts=1, evidence_verified=True), RecoveryAction.PAUSE)

        # 模拟后续接入产物核验。次数已经用尽，恢复旧成功仍不需要发起新的尝试。
        confirmed = replace(latest, result_ref="artifact-1")
        self.assertIs(decide(confirmed, max_attempts=1), RecoveryAction.PAUSE)
        self.assertIs(decide(confirmed, max_attempts=1, evidence_verified=True), RecoveryAction.RESTORE)
        self.assertIs(decide(replace(confirmed, sdk_session_id=None), max_attempts=1,
                             evidence_verified=True), RecoveryAction.PAUSE)

    def test_retry_reuses_failure_classification_and_checks_current_budget(self):
        """恢复时沿用原失败分类并检查当前尝试上限，不能仅因还有次数就自动重试。"""
        failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                                 error_message="任务尚未发出", retryable=True)
        self.assertTrue(self.journal.record_failure(self.ticket, self.begin(), failure, clock=lambda: 4_000))
        before = self.store.get(self.run_id)
        step = before.steps[0]
        self.assertEqual((step.status, step.next_retry_at), (StepStatus.PENDING, 9_000))

        # 同一条失败记录在不同预算下有不同动作。决定 RETRY 不会提前领取或再次扣减次数。
        latest = self.journal.latest(self.run_id, step.step_id)
        decide = RecoveryManager().decide
        self.assertIs(decide(latest, max_attempts=step.max_attempts), RecoveryAction.RETRY)
        self.assertIs(decide(latest, max_attempts=1), RecoveryAction.BLOCK)
        self.assertIsNone(self.store.next_step(now=8_999))
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertEqual(self.journal.latest(self.run_id, step.step_id), latest)
