"""执行日志的回归测试。只验证现有登记、成功确认和数据库约束，重试练习另见 journal_lab。"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_workflow.database import open_database
from agent_workflow.db_time import db_time
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.turn_store import ExecutionConflict, ExecutionJournal
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class JournalFixture(unittest.TestCase):
    """每例创建独立任务。A 在 2 000 毫秒领取，票据恰好在 10 000 毫秒失效。"""

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "attempts.sqlite3"
        prepare_database(self.path)
        self.db = self.enterContext(closing(open_database(self.path)))
        self.store = SQLiteWorkerStore(self.path)
        self.journal = ExecutionJournal(self.path)
        self.run_id = submit_task(self.store, "journal", now=1_000)
        self.ticket = self.store.claim(self.run_id, "execute-1", "A", now=2_000, ttl=8_000)
        self.snapshot = self.store.get(self.run_id)
        self.step = self.snapshot.steps[0]

    def begin(self):
        return self.journal.begin(self.snapshot.run, self.step, "sdk-A", "查磁盘", lambda: 3_000)

    def complete(self, invocation):
        return self.journal.complete(self.snapshot.run, self.step, invocation,
                                     session_id="sdk-A", turn_id="sdk-turn", answer="完成", clock=lambda: 4_000)

    def seed_failure(self, *, status="FAILED", retryable=1):
        """直接准备一条历史证据，隔离读取、领取和恢复练习，不借用待手写的写入方法。"""
        with self.db:
            self.db.execute("""
                UPDATE workflow_agent_turns SET status=?, retryable=?, completed_at=?,
                    error_code='BEFORE_INPUT', error_message='请求没有发出'
                WHERE run_id=? AND step_id='execute-1' AND attempt_no=1
            """, (status, retryable, db_time(4_000), self.run_id))


class JournalSchemaTests(JournalFixture):
    def test_success_preserves_invocation_and_binds_only_after_confirmation(self):
        invocation = self.begin()
        self.assertEqual(self.db.execute("""
            SELECT epoch, attempt_no, status, invocation_id, worker_id, harness_profile,
                   sdk_session_id, turn_id, prompt_chars FROM workflow_agent_turns
        """).fetchone(), (1, 1, "STARTED", invocation, "A", "local_v1", "sdk-A", None, 3))
        self.assertIsNone(self.store.get(self.run_id).run.external_session_id)
        with self.assertRaises(ExecutionConflict):
            self.complete("another-invocation")
        self.assertEqual(self.complete(invocation), "sdk-turn")
        self.assertEqual(self.db.execute("""
            SELECT invocation_id, turn_id, status, answer_chars FROM workflow_agent_turns
        """).fetchall(), [(invocation, "sdk-turn", "COMPLETED", 2)])
        self.assertEqual(self.store.get(self.run_id).run.external_session_id, "sdk-A")
        with self.assertRaises(ExecutionConflict):
            self.complete(invocation)

    def test_two_connections_cannot_register_the_same_lease_twice(self):
        barrier = Barrier(2)

        def compete():
            barrier.wait(timeout=5)
            try:
                return self.begin()
            except ExecutionConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete) for _ in range(2)]
            self.assertEqual(sum(f.result() is not None for f in futures), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (1,))

    def test_takeover_cannot_resend_started_or_accept_late_success(self):
        invocation = self.begin()
        self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        current = self.store.get(self.run_id)
        with self.assertRaises(ExecutionConflict):
            self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 10_001)
        with self.assertRaises(ExecutionConflict):
            self.journal.complete(self.snapshot.run, self.step, invocation, session_id="sdk-A",
                                  answer="迟到的结果", clock=lambda: 10_002)
        self.assertEqual(self.store.get(self.run_id), current)
        self.assertEqual(self.db.execute("SELECT epoch, status FROM workflow_agent_turns").fetchall(),
                         [(1, "STARTED")])

    def insert_started(self, epoch, attempt, invocation):
        """只测试表约束。模拟跳过一个纯核验代次，允许第 3 代才发生第 2 次调用。"""
        with self.db:
            self.db.execute("""
                INSERT INTO workflow_agent_turns
                    (run_id, step_id, epoch, attempt_no, invocation_id, status, prompt_chars,
                     started_at, worker_id, harness_profile, sdk_session_id)
                VALUES (?, 'execute-1', ?, ?, ?, 'STARTED', 3, ?, 'C', 'local_v1', 'sdk-C')
            """, (self.run_id, epoch, attempt, invocation, db_time(12_000)))

    def test_new_attempt_requires_safe_failure_and_distinct_identifiers(self):
        invocation = self.begin()
        for status in ("STARTED", "UNKNOWN", "FAILED"):
            if status != "STARTED":
                self.seed_failure(status=status, retryable=0)
            with self.subTest(status=status), self.assertRaises(sqlite3.IntegrityError):
                self.insert_started(3, 2, "second")
        self.seed_failure()
        for values in ((1, 1, "second"), (3, 1, "second"), (3, 2, invocation), (2, 3, "second")):
            with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                self.insert_started(*values)
        self.insert_started(3, 2, "second")
        self.assertEqual(self.db.execute("""
            SELECT epoch, attempt_no, status FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, 1, "FAILED"), (3, 2, "STARTED")])

    def test_inconsistent_receipts_and_unsafe_retry_are_rejected(self):
        self.begin()
        # 每个负例单独回滚，确保下一次断言仍以原来的 STARTED 为起点。
        for change in ("retryable=1", "turn_id='fake'", "adopted_epoch=2",
                       "status='FAILED', completed_at=started_at",
                       "status='COMPLETED', completed_at=started_at, answer_chars=2"):
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute(f"UPDATE workflow_agent_turns SET {change}")
        self.seed_failure(status="UNKNOWN", retryable=0)
        for change in ("retryable=1", "error_message='   '", "error_code=NULL", "error_message=printf('%501d',1)"):
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute(f"UPDATE workflow_agent_turns SET {change}")

    def test_step_budget_and_cooldown_are_independent_of_claim_count(self):
        self.assertEqual((self.step.max_attempts, self.step.next_retry_at), (3, None))
        for change in ("max_attempts=0", "max_attempts=1.5", "next_retry_at=created_at"):
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute(f"UPDATE workflow_steps SET {change}")
        self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        self.assertEqual(self.db.execute("SELECT epoch, max_attempts FROM workflow_steps").fetchone(), (2, 3))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))
