"""用两代以上的真实 SQLite 租约演练接管。只替换 SDK 与受控工作区，不访问线上模型。"""

from dataclasses import replace
from unittest.mock import Mock, patch

from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus, Candidate, StepStatus
from agent_workflow.workflow.execution.executor import CandidateReader
from agent_workflow.workflow.execution.contracts import AgentExecutor, AttemptInterrupted, HealthCheckResult, WorkerOutcome
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from agent_workflow.workflow.scheduling.heartbeat import LeaseHeartbeat
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from tests.workflow.test_execution_journal import JournalFixture


class AdoptionGuardTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.invocation = self.begin()
        self.candidate = Candidate(run_id=self.run_id, step_id=self.step.step_id, candidate_sha="a" * 40,
                                   source_branch="agent/test", diff_ref="diff-1", created_at=4_000)
        self.result = StepResult(event=WorkflowEvent.PATCH_READY, turn_id="turn", candidate=self.candidate)
        self.journal.complete(self.snapshot.run, self.step, self.invocation, session_id="sdk-A",
                              turn_id="turn", answer="完成", clock=lambda: 4_000,
                              result_ref=self.candidate.result_ref, finish_reason="completed")
        self.b = self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_123)

    def adopt(self, ticket, now=10_010):
        return self.journal.adopt(ticket, self.invocation, result_ref=self.candidate.result_ref, clock=lambda: now)

    def test_only_current_holder_can_adopt_once_with_exact_receipt(self):
        self.assertFalse(self.adopt(self.ticket, 5_000))
        self.assertFalse(self.adopt(replace(self.b, owner="other")))
        self.assertFalse(self.adopt(replace(self.b, run_version=self.b.run_version + 1)))
        self.assertFalse(self.adopt(replace(self.b, lease_until=self.b.lease_until + 1)))
        self.assertFalse(self.adopt(self.b, self.b.lease_until))
        for invocation, ref in (("wrong", self.candidate.result_ref), (self.invocation, " "),
                                (self.invocation, "git:" + "b" * 40)):
            self.assertFalse(self.journal.adopt(self.b, invocation, result_ref=ref, clock=lambda: 10_010))
        self.assertFalse(ExecutionJournal(self.path, profile="ds_v1").adopt(
            self.b, self.invocation, result_ref=self.candidate.result_ref, clock=lambda: 10_010))
        latest = self.journal.latest(self.run_id, self.step.step_id)
        self.assertIsNone(latest.adopted_epoch)
        self.assertTrue(self.adopt(self.b))
        self.assertFalse(self.adopt(self.b))
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id), replace(latest, adopted_epoch=2))

    def test_session_changed_or_success_not_confirmed_cannot_adopt(self):
        with self.db:
            self.db.execute("UPDATE workflow_runs SET external_session_id='sdk-other'")
        self.assertFalse(self.adopt(self.b))
        with self.db:
            self.db.execute("UPDATE workflow_runs SET external_session_id='sdk-A'")
            self.db.execute("UPDATE workflow_agent_turns SET status='STARTED', completed_at=NULL, "
                            "turn_id=NULL, answer_chars=NULL")
        self.assertFalse(self.adopt(self.b))

    def test_reclaimed_after_adoption_requires_new_evidence_and_live_lease(self):
        # B 采纳后也宕机。C 不能沿用 B 的批准，B 的迟到提交也不能改变 C 的租约。
        self.assertTrue(self.adopt(self.b))
        c = self.store.claim(self.run_id, self.step.step_id, "C", now=18_123, ttl=8_000)
        self.assertFalse(self.store.finish(self.b, now=18_124, result=self.result))
        with self.assertRaisesRegex(ValueError, "轮次凭据"):
            self.store.finish(c, now=18_124, result=self.result)
        self.assertTrue(self.adopt(c, 18_125))
        forged = replace(self.result, candidate=replace(self.candidate, candidate_sha="b" * 40))
        with self.assertRaisesRegex(ValueError, "结果引用"):
            self.store.finish(c, now=18_126, result=forged)
        # 入参仍在租期内，但等到数据库取得写锁时已经到期。
        late = SQLiteWorkerStore(self.path, clock=lambda: c.lease_until)
        self.assertFalse(late.finish(c, now=18_127, result=self.result))
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id).adopted_epoch, 3)
        self.assertEqual(len(self.store.get(self.run_id).steps), 1)


class RecoveryRunnerTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.now = 10_000
        self.executor = Mock(spec=AgentExecutor)
        self.executor.journal = self.journal
        self.executor.candidates = Mock(spec=CandidateReader)
        self.executor.health_check.return_value = HealthCheckResult(True, "离线")
        self.runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: self.now)

    def reject_before_input(self, run, step, *, prompt):
        invocation = self.journal.begin(run, step, "sdk-B", prompt, lambda: self.now)
        raise AttemptInterrupted(invocation, AttemptFailure(
            status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
            error_message="已确认业务输入未发出", retryable=True,
        ))

    def test_no_prior_attempt_then_safe_retry_waits_for_queue_and_blocks_at_limit(self):
        # A 领取后在 begin 前退出。B 是第 2 代，实际只消耗第 1 次尝试。
        with self.db:
            self.db.execute("UPDATE workflow_steps SET max_attempts=2")
        self.executor.execute.side_effect = self.reject_before_input
        with patch.object(self.store, "finish") as finish:
            self.assertIs(self.runner.run_once("B"), WorkerOutcome.RETRY_SCHEDULED)
            step, = self.store.get(self.run_id).steps
            self.assertEqual((step.status, step.next_retry_at, step.owner), (StepStatus.PENDING, 15_000, None))
            self.now = 14_999
            self.assertIs(self.runner.run_once("C"), WorkerOutcome.IDLE)
            self.now = 15_000
            self.assertIs(self.runner.run_once("C"), WorkerOutcome.BLOCKED)
            finish.assert_not_called()
        self.assertEqual(self.executor.execute.call_count, 2)
        self.assertIs(self.store.get(self.run_id).run.status, WorkflowState.BLOCKED)
        self.assertEqual(self.db.execute(
            "SELECT epoch, attempt_no, status FROM workflow_agent_turns ORDER BY attempt_no"
        ).fetchall(), [(2, 1, "FAILED"), (3, 2, "FAILED")])

    def test_unknown_previous_effect_does_not_replay(self):
        self.begin()
        self.assertIs(self.runner.run_once("B"), WorkerOutcome.PAUSED)
        self.executor.execute.assert_not_called()
        self.executor.candidates.find.assert_not_called()
        self.assertIs(self.journal.latest(self.run_id, self.step.step_id).status, AttemptStatus.STARTED)

    def test_missing_receipt_reference_does_not_trust_answer_or_latest_git_head(self):
        self.complete(self.begin())
        self.assertIs(self.runner.run_once("B"), WorkerOutcome.PAUSED)
        self.executor.execute.assert_not_called()
        self.executor.candidates.find.assert_not_called()

    def test_adoption_denied_after_verification_stops_before_finish(self):
        # B 正在读工作区时租约过期，C 先领取。即使 B 手中的候选正确，写锁内也要拒绝。
        candidate = Candidate(run_id=self.run_id, step_id=self.step.step_id, candidate_sha="a" * 40,
                              source_branch="agent/test", diff_ref="diff-1", created_at=4_000)
        self.journal.complete(self.snapshot.run, self.step, self.begin(), session_id="sdk-A",
                              answer="完成", clock=lambda: 4_000, result_ref=candidate.result_ref)

        def take_over(run, step):
            self.assertIsNotNone(self.store.claim(run.run_id, step.step_id, "C", now=step.lease_until, ttl=8_000))
            return candidate

        self.executor.candidates.find.side_effect = take_over
        with patch.object(self.store, "finish") as finish:
            self.assertIs(self.runner.run_once("B"), WorkerOutcome.LEASE_LOST)
            finish.assert_not_called()
        self.executor.execute.assert_not_called()
        self.assertEqual(self.store.get(self.run_id).steps[0].owner, "C")
        self.assertIsNone(self.journal.latest(self.run_id, self.step.step_id).adopted_epoch)

    def test_changed_limit_blocks_previously_scheduled_retry(self):
        self.executor.execute.side_effect = self.reject_before_input
        self.assertIs(self.runner.run_once("B"), WorkerOutcome.RETRY_SCHEDULED)
        with self.db:
            self.db.execute("UPDATE workflow_steps SET max_attempts=1")
        self.now = 15_000
        self.assertIs(self.runner.run_once("C"), WorkerOutcome.BLOCKED)
        self.executor.execute.assert_called_once()
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id).attempt_no, 1)

    def test_lost_during_interruption_does_not_write_failure_or_finish(self):
        self.executor.execute.side_effect = self.reject_before_input
        with patch.object(LeaseHeartbeat, "start"), patch.object(LeaseHeartbeat, "stop", return_value=None), \
                patch.object(self.store, "finish") as finish:
            self.assertIs(self.runner.run_once("B"), WorkerOutcome.LEASE_LOST)
            finish.assert_not_called()
        self.assertIs(self.journal.latest(self.run_id, self.step.step_id).status, AttemptStatus.STARTED)

    def test_renewed_ticket_required_for_failure(self):
        self.executor.execute.side_effect = self.reject_before_input

        def renew_before_stop(heartbeat):
            return self.store.renew(heartbeat.ticket, now=self.now + 1, ttl=30_000)

        with patch.object(LeaseHeartbeat, "start"), patch.object(LeaseHeartbeat, "stop", renew_before_stop):
            self.assertIs(self.runner.run_once("B"), WorkerOutcome.RETRY_SCHEDULED)
