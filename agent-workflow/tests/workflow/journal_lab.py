"""第 06 题手写验收。按 docs/execution-journal.md 分组运行，尚未实现的组应当失败。

用现有仓储生成真实的工单和票据。只通过测试数据构造断电现场，不调用 SDK 或修改开发库。
"""

import sqlite3
import unittest
from dataclasses import replace

from agent_workflow.db_time import db_time
from agent_workflow.workflow.domain.entities import (
    AgentAttempt, AttemptErrorCode, AttemptFailure, AttemptStatus, Candidate, StepStatus,
)
from agent_workflow.workflow.domain.recovery import RecoveryAction, RecoveryManager, RetryPolicy
from agent_workflow.workflow.domain.errors import ExecutionInterrupted
from agent_workflow.workflow.execution.contracts import AttemptInterrupted
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.turn_store import ExecutionConflict
from tests.workflow.test_execution_journal import JournalFixture
from tests.workflow.test_workflow_lease import submit_task


class LatestTests(JournalFixture):
    def test_empty_then_started_then_completed(self):
        """首次登记前查不到尝试，登记后显示已开始，确认回执后能查到轮次和完成时间。"""
        # 两张工单都叫 execute-1，漏写 run_id 会读到别人的结果。
        invocation = self.begin()
        other = submit_task(self.store, "other", now=3_000)
        self.assertIsNone(self.journal.latest(other, self.step.step_id))
        self.assertIsNone(self.journal.latest(self.run_id, "execute-2"))
        started = self.journal.latest(self.run_id, self.step.step_id)
        self.assertIsInstance(started, AgentAttempt)
        self.assertIs(started.status, AttemptStatus.STARTED)
        self.assertEqual((started.invocation_id, started.started_at, started.completed_at),
                         (invocation, 3_000, None))
        self.complete(invocation)
        completed = self.journal.latest(self.run_id, self.step.step_id)
        self.assertEqual(completed, replace(started, status=AttemptStatus.COMPLETED,
                                            completed_at=4_000, answer_chars=2, turn_id="sdk-turn"))

    def test_same_second_reads_latest_attempt_and_decodes_types(self):
        """同一秒内出现多次尝试时按尝试序号读取最新一条，并还原错误枚举和重试标志。"""
        self.begin()
        self.seed_failure()
        with self.db:
            self.db.execute("""
                INSERT INTO workflow_agent_turns
                    (run_id, step_id, epoch, attempt_no, invocation_id, status, prompt_chars, started_at,
                     harness_profile, completed_at, error_code, error_message, retryable)
                SELECT run_id, step_id, 3, 2, 'second', 'FAILED', 3, started_at,
                       harness_profile, completed_at, 'SDK_REJECTED', '暂时拒绝', 1
                FROM workflow_agent_turns
            """)
        last = self.journal.latest(self.run_id, self.step.step_id)
        self.assertEqual((last.invocation_id, last.attempt_no, last.epoch), ("second", 2, 3))
        self.assertIs(last.error_code, AttemptErrorCode.SDK_REJECTED)
        self.assertIs(last.retryable, True)


class PolicyTests(unittest.TestCase):
    def test_wait_and_round_up_without_sleeping(self):
        """按尝试次数计算下次领取时间并向上取整到秒，达到次数上限则不再排队。"""
        policy = RetryPolicy()
        self.assertEqual(policy.next_retry_at(1, now=4_000, max_attempts=3), 9_000)
        self.assertEqual(policy.next_retry_at(2, now=4_001, max_attempts=3), 35_000)
        self.assertIsNone(policy.next_retry_at(3, now=4_000, max_attempts=3))
        self.assertIsNone(policy.next_retry_at(1, now=4_000, max_attempts=1))
        custom = RetryPolicy(delays_ms=(1_200,))
        self.assertEqual(custom.next_retry_at(4, now=4_100, max_attempts=5), 6_000)

    def test_invalid_policy_never_becomes_an_immediate_retry(self):
        """空退避表、非正间隔或无效次数必须报错，不能退化为立即重试。"""
        for delays, attempt, limit in (((), 1, 2), ((0,), 1, 2), ((5,), 0, 2), ((5,), 1, 0)):
            with self.assertRaises(ValueError, msg=f"{delays=}, {attempt=}, {limit=}"):
                RetryPolicy(delays_ms=delays).next_retry_at(attempt, now=0, max_attempts=limit)

    def test_decide_uses_evidence_before_budget(self):
        """接管时先区分未执行、未知副作用、明确失败与已核实成功，仅安全失败才检查重试次数。"""
        # 本组不依赖 latest，方便先在调试器里观察纯函数的不同分支。
        base = AgentAttempt(
            run_id=17, step_id="execute-1", invocation_id="i", epoch=3, attempt_no=1,
            status=AttemptStatus.STARTED, harness_profile="local_v1", worker_id="A",
            sdk_session_id="sdk-A", turn_id=None, external_turn=None, prompt_chars=3,
            answer_chars=None, started_at=3_000, completed_at=None, error_code=None,
            error_message=None, retryable=False, finish_reason=None, result_ref=None, adopted_epoch=None,
        )
        safe = replace(base, status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                       error_message="未发送", completed_at=4_000, retryable=True)
        unknown = replace(safe, status=AttemptStatus.UNKNOWN, error_code=AttemptErrorCode.TIMEOUT,
                          error_message="未收到回执", retryable=False)
        done = replace(base, status=AttemptStatus.COMPLETED, completed_at=4_000,
                       turn_id="t1", answer_chars=2, result_ref="artifact-1")
        decide = RecoveryManager().decide
        self.assertIs(decide(None, max_attempts=3), RecoveryAction.EXECUTE)
        self.assertIs(decide(base, max_attempts=3), RecoveryAction.PAUSE)
        self.assertIs(decide(unknown, max_attempts=1), RecoveryAction.PAUSE)
        self.assertIs(decide(safe, max_attempts=2), RecoveryAction.RETRY)
        self.assertIs(decide(safe, max_attempts=1), RecoveryAction.BLOCK)
        self.assertIs(decide(replace(safe, retryable=False), max_attempts=3), RecoveryAction.BLOCK)
        self.assertIs(decide(done, max_attempts=1), RecoveryAction.PAUSE)
        self.assertIs(decide(done, max_attempts=1, evidence_verified=True), RecoveryAction.RESTORE)


class FailureTests(JournalFixture):
    failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                             error_message="业务请求未发出", retryable=True)

    def record(self, invocation, *, ticket=None, failure=None, now=4_001):
        return self.journal.record_failure(ticket or self.ticket, invocation, failure or self.failure,
                                           clock=lambda: now)

    def test_adapter_error_carries_evidence_but_displays_safe_message_only(self):
        """适配器异常向恢复流程携带尝试证据，对外只展示允许公开的错误说明。"""
        error = AttemptInterrupted("invocation-secret", self.failure)
        self.assertIsInstance(error, ExecutionInterrupted)
        self.assertEqual(error.invocation_id, "invocation-secret")
        self.assertIs(error.failure, self.failure)
        self.assertEqual(str(error), self.failure.error_message)

    def test_safe_failure_schedules_once_and_releases_lease(self):
        """明确未发送业务输入时仅安排一次退避重试，并及时释放当前租约。"""
        invocation = self.begin()
        self.assertTrue(self.record(invocation))
        self.assertFalse(self.record(invocation))  # 不能重复入队、扣次数、追加事件。
        snapshot = self.store.get(self.run_id)
        step = snapshot.steps[0]
        self.assertEqual((step.status, step.owner, step.lease_until, step.next_retry_at),
                         (StepStatus.PENDING, None, None, 10_000))
        self.assertEqual((snapshot.run.status, snapshot.run.version, snapshot.run.retries_left),
                         (WorkflowState.EXECUTING, 3, self.snapshot.run.retries_left))
        self.assertEqual(self.db.execute("""
            SELECT invocation_id, status, error_code, error_message, retryable, completed_at
            FROM workflow_agent_turns
        """).fetchall(), [(invocation, "FAILED", "BEFORE_INPUT", "业务请求未发出", 1, db_time(4_001))])
        events = self.store.events(self.run_id, after_seq=2, limit=10)
        self.assertEqual([(e.event_type, e.run_version) for e in events], [("STEP_RETRY_SCHEDULED", 3)])

    def test_unknown_is_paused_and_never_scheduled(self):
        """无法确认工具是否已执行时暂停并记录未知结果，不设置自动重试时间。"""
        invocation = self.begin()
        unknown = AttemptFailure(status=AttemptStatus.UNKNOWN, error_code=AttemptErrorCode.TIMEOUT,
                                 error_message="请求已发送，未取得回执")
        with self.assertRaises(ValueError):
            self.record(invocation, failure=replace(unknown, retryable=True))
        self.assertTrue(self.record(invocation, failure=unknown))
        snapshot = self.store.get(self.run_id)
        self.assertEqual((snapshot.steps[0].status, snapshot.run.status),
                         (StepStatus.FAILED, WorkflowState.EXECUTING))
        self.assertEqual(self.db.execute("SELECT status, retryable FROM workflow_agent_turns")
                         .fetchone(), ("UNKNOWN", 0))
        self.assertEqual(self.store.events(self.run_id, after_seq=2, limit=1)[0].event_type, "STEP_PAUSED")
        self.assertIsNone(self.store.next_step(now=999_000))

    def test_last_allowed_failure_blocks_even_if_safe(self):
        """允许的最后一次尝试失败时，即使能够安全重做也要停止自动排队。"""
        with self.db:
            self.db.execute("UPDATE workflow_steps SET max_attempts=1")
        self.assertTrue(self.record(self.begin()))
        snapshot = self.store.get(self.run_id)
        self.assertIs(snapshot.run.status, WorkflowState.BLOCKED)
        self.assertIsNone(snapshot.steps[0].next_retry_at)
        self.assertIsNone(self.store.next_step(now=999_000))

    def test_permanent_failure_does_not_spend_remaining_attempts(self):
        """确定不能靠重试解决的失败直接阻止执行，不继续消耗剩余次数。"""
        denied = replace(self.failure, error_code=AttemptErrorCode.PERMISSION_DENIED,
                         error_message="无工作区权限", retryable=False)
        self.assertTrue(self.record(self.begin(), failure=denied))
        self.assertIs(self.store.get(self.run_id).run.status, WorkflowState.BLOCKED)
        self.assertEqual(self.store.events(self.run_id, after_seq=2, limit=1)[0].event_type, "EXECUTION_BLOCKED")

    def test_wrong_invocation_stale_ticket_and_takeover_are_noops(self):
        """调用编号错误、票据过期或已被他人接管时，旧 Worker 无权改写失败记录。"""
        invocation = self.begin()
        self.assertFalse(self.record("wrong"))
        renewed = self.store.renew(self.ticket, now=4_000, ttl=9_000)
        self.assertFalse(self.record(invocation))  # 同一 owner 和 epoch，但票据已过时。
        self.assertFalse(self.record(invocation, ticket=renewed, now=13_000))
        self.store.claim(self.run_id, self.step.step_id, "B", now=13_000, ttl=8_000)
        before = self.store.get(self.run_id)
        self.assertFalse(self.record(invocation, ticket=renewed, now=13_001))
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_outbox_failure_rolls_back_journal_and_step(self):
        """任务动态写入失败时同步回滚执行日志和步骤更新，保持两者状态一致。"""
        invocation = self.begin()
        # 人为让最后一次写入失败。必须保留原票据和 STARTED，避免丢失恢复入口。
        self.db.execute("""
            CREATE TRIGGER reject_event BEFORE INSERT ON workflow_outbox
            BEGIN SELECT RAISE(ABORT, '事件写入失败'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.record(invocation)
        self.assertEqual(self.store.get(self.run_id), self.snapshot)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))


class RetryQueueTests(JournalFixture):
    def test_three_attempts_stop_without_creating_a_fourth(self):
        """最多允许三次尝试时第三次失败即停止，不能生成第四条调用记录。"""
        # 完整走三轮，跳过真实等待。前两次允许重领，第三次失败必须收口。
        for number, (ticket_time, failed_at) in enumerate(((2_000, 4_000), (9_000, 10_000),
                                                             (40_000, 41_000)), start=1):
            ticket = self.ticket if number == 1 else self.store.claim(
                self.run_id, self.step.step_id, f"worker-{number}", now=ticket_time, ttl=8_000,
            )
            snapshot = self.store.get(self.run_id)
            invocation = self.journal.begin(snapshot.run, snapshot.steps[0], f"sdk-{number}",
                                            "查磁盘", lambda: ticket_time + 1)
            self.assertTrue(self.journal.record_failure(
                ticket, invocation, FailureTests.failure, clock=lambda: failed_at,
            ))
        self.assertEqual(self.db.execute("""
            SELECT attempt_no, status FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, "FAILED"), (2, "FAILED"), (3, "FAILED")])
        self.assertIs(self.store.get(self.run_id).run.status, WorkflowState.BLOCKED)
        self.assertIsNone(self.store.claim(self.run_id, self.step.step_id, "D", now=99_000, ttl=8_000))

    def test_due_boundary_claim_and_second_begin(self):
        """退避期恰好结束时可再次领取同一步骤，并登记第二次尝试。"""
        self.begin()
        self.seed_failure()
        # 构造退避中的 PENDING，绕开练习 3，单测 next_step 和直接指定主键的 claim。
        with self.db:
            self.db.execute("""
                UPDATE workflow_steps SET status='PENDING', owner=NULL, lease_until=NULL,
                    lease_fraction='000', next_retry_at=?
            """, (db_time(9_000),))
        self.assertIsNone(self.store.next_step(now=8_999))
        self.assertIsNone(self.store.claim(self.run_id, self.step.step_id, "B", now=8_999, ttl=8_000))
        self.assertEqual(self.store.next_step(now=9_000), self.store.get(self.run_id).steps[0])
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=9_000, ttl=8_000)
        self.assertEqual(ticket.epoch, 2)
        current = self.store.get(self.run_id)
        self.assertIsNone(current.steps[0].next_retry_at)
        self.journal.begin(current.run, current.steps[0], "sdk-B", "查磁盘", lambda: 9_001)
        with self.assertRaises(ExecutionConflict):
            self.journal.begin(current.run, current.steps[0], "sdk-B", "查磁盘", lambda: 9_002)
        self.assertEqual(self.db.execute("""
            SELECT attempt_no, epoch, status FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, 1, "FAILED"), (2, 2, "STARTED")])


class AdoptionTests(JournalFixture):
    def test_recover_receipt_after_crash_between_complete_and_finish(self):
        """回执已落库但步骤未提交时进程退出，后继 Worker 可以核实并复用已有成功结果。"""
        invocation = self.begin()
        self.complete(invocation)
        with self.db:
            self.db.execute("UPDATE workflow_agent_turns SET result_ref='artifact-1'")
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        candidate = Candidate(run_id=self.run_id, step_id=self.step.step_id, candidate_sha="a" * 40,
                              source_branch="agent/test", diff_ref="diff-1", created_at=4_000)
        result = StepResult(event=WorkflowEvent.PATCH_READY, turn_id="sdk-turn", candidate=candidate)
        with self.assertRaisesRegex(ValueError, "轮次凭据"):
            self.store.finish(ticket, now=10_001, result=result)
        self.assertFalse(self.journal.adopt(ticket, invocation, result_ref="wrong", clock=lambda: 10_002))
        self.assertTrue(self.journal.adopt(ticket, invocation, result_ref="artifact-1", clock=lambda: 10_003))
        self.assertTrue(self.store.finish(ticket, now=10_004, result=result))
        self.assertFalse(self.store.finish(ticket, now=10_005, result=result))
        self.assertIs(self.store.get(self.run_id).run.status, WorkflowState.EXECUTING)
        self.assertEqual(self.store.get(self.run_id).steps[-1].step_id, "execute-2")
        self.assertEqual(self.db.execute("""
            SELECT epoch, adopted_epoch, attempt_no, invocation_id FROM workflow_agent_turns
        """).fetchall(), [(1, 2, 1, invocation)])
