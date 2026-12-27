"""SQLiteWorkerStore 延迟重领。用真实失败事务准备队列，显式传入时间，不休眠、不调用 SDK。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from agent_workflow.db_time import db_time
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus, StepStatus
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowState
from tests.workflow.test_execution_journal import JournalFixture
from tests.workflow.test_workflow_lease import submit_task


class RetryClaimTests(JournalFixture):
    def setUp(self):
        super().setUp()
        # A 在 2 秒领取，3 秒登记，4 秒确认请求未发出。默认退避 5 秒，9 秒整可领。
        failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                                 error_message="业务输入未发出", retryable=True)
        self.assertTrue(self.journal.record_failure(self.ticket, self.begin(), failure, clock=lambda: 4_000))
        self.waiting = self.store.get(self.run_id)
        self.assertEqual(self.waiting.steps[0].next_retry_at, 9_000)

    def test_due_boundary_and_new_lease_do_not_start_another_attempt(self):
        """到达退避截止时刻即可领取新租约，单纯领取不会创建下一条模型调用记录。"""
        # 知道主键也不能绕过等待。提前 1 毫秒，两条入口都要拒绝，数据库保持不变。
        self.assertIsNone(self.store.next_step(now=8_999))
        self.assertIsNone(self.store.claim(self.run_id, self.step.step_id, "B", now=8_999, ttl=8_125))
        self.assertEqual(self.store.get(self.run_id), self.waiting)

        # 到期时只读查询仍能看到旧的重试时间。只有领取成功才能清空它。
        self.assertEqual(self.store.next_step(now=9_000), self.waiting.steps[0])
        self.assertEqual(self.store.get(self.run_id), self.waiting)
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=9_000, ttl=8_125)
        self.assertIsNotNone(ticket)
        current = self.store.get(self.run_id)
        step, = current.steps
        self.assertEqual((step.step_id, step.status, step.owner, step.epoch, step.lease_until, step.next_retry_at),
                         (self.step.step_id, StepStatus.RUNNING, "B", 2, 17_125, None))
        self.assertEqual((ticket.epoch, ticket.lease_until, ticket.run_version), (2, 17_125, 4))
        self.assertEqual((current.run.status, current.run.version, current.run.retries_left),
                         (WorkflowState.EXECUTING, 4, self.waiting.run.retries_left))

        # 领取只是换持有人。第 2 次尝试要等后续 begin 才能新增，旧的失败凭据仍可查询。
        latest = self.journal.latest(self.run_id, self.step.step_id)
        self.assertEqual((latest.attempt_no, latest.epoch, latest.status), (1, 1, AttemptStatus.FAILED))
        self.assertIsNone(self.store.next_step(now=17_124))
        self.assertEqual(self.store.next_step(now=17_125), step)

    def test_waiting_retry_does_not_hide_another_task(self):
        """队首任务尚在等待重试时，其他到期任务应能被正常发现和领取。"""
        other = submit_task(self.store, "other", now=5_000)
        self.assertEqual(self.store.next_step(now=8_999).run_id, other)
        # 到期后重新参与原队列排序，保留步骤最初的创建时间。
        self.assertEqual(self.store.next_step(now=9_001).run_id, self.run_id)

    def test_claim_rechecks_postponed_retry_after_reading_candidate(self):
        """查询候选后重试时间被推迟，实际领取时必须重新判断并拒绝提前执行。"""
        candidate = self.store.next_step(now=9_000)
        self.assertIsNotNone(candidate)
        # 模拟另一条连接在读候选和申请写锁之间推迟了时间，旧快照不能用于提前领取。
        with self.db:
            self.db.execute("""
                UPDATE workflow_steps SET next_retry_at = ? WHERE run_id = ? AND step_id = ?
            """, (db_time(12_000), candidate.run_id, candidate.step_id))
        before = self.store.get(self.run_id)
        self.assertIsNone(self.store.claim(candidate.run_id, candidate.step_id, "B", now=9_001, ttl=8_000))
        self.assertEqual(self.store.get(self.run_id), before)

    def test_only_one_worker_can_claim_a_due_retry(self):
        """多个 Worker 同时争抢到期的重试步骤时只有一个能取得租约。"""
        # 两个独立连接先同时看见候选，再竞争同一个步骤。只允许一次版本变更和一条事件。
        ready = Barrier(2, timeout=5)

        def compete(owner):
            store = SQLiteWorkerStore(self.path)
            candidate = store.next_step(now=9_000)
            ready.wait()
            self.assertIsNotNone(candidate)
            return store.claim(candidate.run_id, candidate.step_id, owner, now=9_000, ttl=8_000)

        with ThreadPoolExecutor(max_workers=2) as pool:
            tickets = list(pool.map(compete, ("B", "C")))
        self.assertEqual(tickets.count(None), 1)
        winner = next(ticket for ticket in tickets if ticket is not None)
        step = self.store.get(self.run_id).steps[0]
        self.assertEqual((step.owner, step.epoch, step.next_retry_at), (winner.owner, 2, None))
        events = self.store.events(self.run_id, after_seq=self.waiting.last_seq, limit=10)
        self.assertEqual([(event.event_type, event.run_version) for event in events], [("STEP_CLAIMED", 4)])

    def test_event_failure_rolls_back_lease_and_restores_retry_time(self):
        """登记重试领取事件失败时回滚租约变更，恢复原来的重试时间。"""
        # 模拟最后一步写事件失败。回滚后仍保留原来的到期时间、版本和失败记录。
        with self.db:
            self.db.execute("""
                CREATE TRIGGER reject_retry BEFORE INSERT ON workflow_outbox
                BEGIN SELECT RAISE(ABORT, '重领事件失败'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "重领事件失败"):
            self.store.claim(self.run_id, self.step.step_id, "B", now=9_000, ttl=8_000)
        self.assertEqual(self.store.get(self.run_id), self.waiting)
        self.assertEqual(self.store.next_step(now=9_000), self.waiting.steps[0])
