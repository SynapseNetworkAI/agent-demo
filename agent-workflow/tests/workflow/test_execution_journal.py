"""执行日志的回归测试。覆盖登记、读取、成功确认、失败事务与数据库约束。"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_workflow.database import open_database
from agent_workflow.db_time import db_time
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus, StepStatus
from agent_workflow.workflow.domain.recovery import RetryPolicy
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowState
from agent_workflow.workflow.persistence.turn_store import ExecutionConflict, ExecutionJournal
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


class LatestReadTests(JournalFixture):
    def test_reader_sees_only_committed_evidence_during_another_write(self):
        """另一个连接正在写入失败记录时，读取者只能看到已经提交的执行证据。"""
        # 另一个连接正在写入诊断，尚未提交。latest 不应抢写锁，也不应读到未提交的值。
        invocation = self.begin()
        with self.db:
            self.db.execute("""
                UPDATE workflow_agent_turns
                SET status='UNKNOWN', completed_at=?, error_code='TIMEOUT', error_message='未收到回执'
                WHERE invocation_id=?
            """, (db_time(4_000), invocation))
            last = self.journal.latest(self.run_id, self.step.step_id)
            self.assertIs(last.status, AttemptStatus.STARTED)
            self.assertIsNone(last.error_code)
            self.assertIs(last.retryable, False)
        # 每次调用都读取新快照，提交后才看到最新证据。
        updated = self.journal.latest(self.run_id, self.step.step_id)
        self.assertIs(updated.status, AttemptStatus.UNKNOWN)
        self.assertIs(updated.error_code, AttemptErrorCode.TIMEOUT)

    def test_invalid_error_code_is_not_treated_as_no_attempt(self):
        """数据库含无效错误码时应明确报错，不能当作从未尝试而再次调用模型。"""
        self.begin()
        self.seed_failure()
        with self.db:
            self.db.execute("UPDATE workflow_agent_turns SET error_code='UNRECOGNIZED'")
        # 读不懂既有记录时必须暴露错误，避免被恢复逻辑当成可以首次执行。
        with self.assertRaises(ValueError):
            self.journal.latest(self.run_id, self.step.step_id)


class FailureWriteTests(JournalFixture):
    failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                             error_message="业务输入未发出", retryable=True)

    def test_technical_retry_uses_attempt_number_even_without_repair_budget(self):
        """验收修复次数用尽仍可按实际调用次数安排技术重试，只核查而未调用的代次不占用次数。"""
        # 工单没有验收修复机会，仍允许对本步骤的临时故障安排技术重试。
        # 模拟中间两代只做核查。epoch=4 时实际只登记过两次，不能按代次算次数。
        self.begin()
        self.seed_failure()
        with self.db:
            self.db.execute("UPDATE workflow_runs SET retries_left=0")
            self.db.execute("UPDATE workflow_steps SET epoch=4")
            self.db.execute("""
                INSERT INTO workflow_agent_turns
                    (run_id, step_id, epoch, attempt_no, invocation_id, status, started_at,
                     prompt_chars, worker_id, harness_profile, sdk_session_id)
                SELECT run_id, step_id, 4, 2, 'second', 'STARTED', ?, 3, worker_id,
                       harness_profile, sdk_session_id FROM workflow_agent_turns
            """, (db_time(5_000),))
        failure = replace(self.failure, finish_reason="error", result_ref="evidence-2")
        self.assertTrue(self.journal.record_failure(
            replace(self.ticket, epoch=4), "second", failure, clock=lambda: 6_001,
            policy=RetryPolicy(delays_ms=(1_000, 3_000)),
        ))
        snapshot = self.store.get(self.run_id)
        self.assertEqual((snapshot.run.status, snapshot.run.retries_left), (WorkflowState.EXECUTING, 0))
        step = snapshot.steps[0]
        self.assertEqual((step.status, step.next_retry_at, step.error),
                         (StepStatus.PENDING, 10_000, failure.error_message))
        # 这次失败更新第二条日志。第一次错误仍可追溯，也没有提前创建第三次尝试。
        self.assertEqual(self.db.execute("""
            SELECT attempt_no, error_message, finish_reason, result_ref
            FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, "请求没有发出", None, None), (2, failure.error_message, "error", "evidence-2")])

    def test_bad_evidence_cannot_change_the_running_attempt(self):
        """失败状态、错误码、重试标志或诊断文字不合法时拒绝修改正在执行的尝试。"""
        invocation = self.begin()
        for invalid in (replace(self.failure, status=AttemptStatus.COMPLETED),
                        replace(self.failure, status=AttemptStatus.UNKNOWN),
                        replace(self.failure, error_code=AttemptErrorCode.TIMEOUT),
                        replace(self.failure, error_code=AttemptErrorCode.PERMISSION_DENIED),
                        replace(self.failure, error_message="   "),
                        replace(self.failure, error_message="错" * 501)):
            with self.subTest(failure=invalid), self.assertRaises(ValueError):
                self.journal.record_failure(self.ticket, invocation, invalid, clock=lambda: 4_000)
        self.assertEqual(self.store.get(self.run_id), self.snapshot)
        self.assertIs(self.journal.latest(self.run_id, self.step.step_id).status, AttemptStatus.STARTED)

    def test_wrong_profile_version_or_millisecond_does_not_close_attempt(self):
        """配置或任务版本不符时拒绝结束尝试，租约到期时间仅差一毫秒也不能放行。"""
        invocation = self.begin()
        for journal, ticket in (
            (ExecutionJournal(self.path, profile="ds_v1"), self.ticket),
            (self.journal, replace(self.ticket, run_version=self.ticket.run_version + 1)),
            (self.journal, replace(self.ticket, lease_until=self.ticket.lease_until + 1)),
        ):
            self.assertFalse(journal.record_failure(ticket, invocation, self.failure, clock=lambda: 4_000))
        self.assertEqual(self.store.get(self.run_id), self.snapshot)
        self.assertIs(self.journal.latest(self.run_id, self.step.step_id).status, AttemptStatus.STARTED)

    def test_late_failure_cannot_overwrite_confirmed_success(self):
        """已确认成功的尝试不能被迟到的失败通知覆盖。"""
        invocation = self.begin()
        self.complete(invocation)
        before = self.store.get(self.run_id)
        self.assertFalse(self.journal.record_failure(self.ticket, invocation, self.failure, clock=lambda: 5_000))
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertIs(self.journal.latest(self.run_id, self.step.step_id).status, AttemptStatus.COMPLETED)

    def test_two_connections_cannot_schedule_the_same_retry_twice(self):
        """两个连接同时记录同一次失败时，只能安排一次退避重试。"""
        invocation = self.begin()
        barrier = Barrier(2)

        def submit():
            barrier.wait(timeout=5)
            return self.journal.record_failure(self.ticket, invocation, self.failure, clock=lambda: 4_000)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            self.assertCountEqual([f.result() for f in futures], [True, False])
        events = self.store.events(self.run_id, after_seq=self.snapshot.last_seq, limit=10)
        self.assertEqual([event.event_type for event in events], ["STEP_RETRY_SCHEDULED"])


class BeginRetryTests(JournalFixture):
    """用真实的失败事务和到期领取准备新票据。整个过程不调用模型，不等待真实时钟。"""

    def fail_and_reclaim(self):
        # 第 1 次已确认业务输入没有发出。4 秒记录失败，等待 5 秒后由 B 重领。
        failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.BEFORE_INPUT,
                                 error_message="业务输入未发出", retryable=True)
        self.assertTrue(self.journal.record_failure(self.ticket, self.begin(), failure, clock=lambda: 4_000))
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=9_000, ttl=8_000)
        self.assertEqual(ticket.epoch, 2)
        return self.store.get(self.run_id)

    def test_first_registration_starts_at_one_after_takeover(self):
        """前任只领取未调用时，接管者首次登记的实际尝试编号仍为一。"""
        # A 没有登记过业务输入，B 虽然持有第 2 代票据，仍然从第 1 次尝试开始。
        self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        current = self.store.get(self.run_id)
        self.journal.begin(current.run, current.steps[0], "sdk-B", "首次执行", lambda: 10_001)
        latest = self.journal.latest(self.run_id, self.step.step_id)
        self.assertEqual((latest.epoch, latest.attempt_no, latest.status), (2, 1, AttemptStatus.STARTED))

    def test_skipped_epoch_does_not_consume_an_attempt(self):
        """中间某代只做核查没有发送输入时，下次调用按历史尝试数连续编号。"""
        self.fail_and_reclaim()
        # B 在 begin 之前退出。17 秒时 C 接管，领取了 3 次，实际只登记过 1 次。
        ticket = self.store.claim(self.run_id, self.step.step_id, "C", now=17_000, ttl=8_000)
        self.assertEqual(ticket.epoch, 3)
        current = self.store.get(self.run_id)
        first = self.journal.latest(self.run_id, self.step.step_id)
        invocation = self.journal.begin(current.run, current.steps[0], "sdk-C", "重试", lambda: 17_001)
        self.assertNotEqual(first.invocation_id, invocation)
        self.assertEqual(self.db.execute("""
            SELECT attempt_no, epoch, status, invocation_id FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, 1, "FAILED", first.invocation_id), (2, 3, "STARTED", invocation)])

    def test_two_connections_cannot_register_the_same_retry_epoch_twice(self):
        """两个连接并发登记同一次重试时，只能为新代次产生一个有效调用编号。"""
        current = self.fail_and_reclaim()
        ready = Barrier(2, timeout=5)

        def compete():
            # 两个连接拿到的是同一张有效票据。先提交者留下 STARTED，后者必须停止。
            journal = ExecutionJournal(self.path)
            ready.wait()
            try:
                return journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 9_001)
            except ExecutionConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete) for _ in range(2)]
            results = [future.result() for future in futures]
        self.assertEqual(results.count(None), 1)
        winner = next(result for result in results if result is not None)
        self.assertEqual(self.db.execute("""
            SELECT epoch, attempt_no, invocation_id FROM workflow_agent_turns WHERE status='STARTED'
        """).fetchall(), [(2, 2, winner)])

    def test_begin_rechecks_budget_under_write_lock(self):
        """领取后尝试上限被调低时，登记前在写锁内重新检查，拒绝超出当前上限的调用。"""
        current = self.fail_and_reclaim()
        # 模拟领取后、登记前上限从 3 调低到 1。旧的步骤快照不能授权第二次调用。
        with self.db:
            self.db.execute("UPDATE workflow_steps SET max_attempts=1")
        self.assertEqual(current.steps[0].max_attempts, 3)
        with self.assertRaises(ExecutionConflict):
            self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 9_001)
        self.assertEqual(self.db.execute("SELECT attempt_no, status FROM workflow_agent_turns").fetchall(),
                         [(1, "FAILED")])

    def test_takeover_after_complete_cannot_send_again(self):
        """接管已确认成功但尚未完成步骤的任务时，不允许重新登记一次模型输入。"""
        # A 已保存成功回执，却没有执行 finish。B 必须先核实结果，不能重新调用 SDK。
        self.complete(self.begin())
        self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        current = self.store.get(self.run_id)
        with self.assertRaises(ExecutionConflict):
            self.journal.begin(current.run, current.steps[0], "sdk-A", "重复调用", lambda: 10_001)
        self.assertEqual(self.db.execute("SELECT attempt_no, status FROM workflow_agent_turns").fetchall(),
                         [(1, "COMPLETED")])

    def test_insert_error_does_not_consume_number_or_hide_database_failure(self):
        """写入尝试失败时保留数据库异常，恢复后重试登记仍使用原本应分配的编号。"""
        current = self.fail_and_reclaim()
        with self.db:
            self.db.execute("""
                CREATE TRIGGER reject_begin BEFORE INSERT ON workflow_agent_turns
                BEGIN SELECT RAISE(ABORT, '登记失败'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "登记失败"):
            self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 9_001)
        # 数据库写入失败时还没有发出业务输入。同代再次登记仍应使用序号 2。
        with self.db:
            self.db.execute("DROP TRIGGER reject_begin")
        self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 9_002)
        self.assertEqual(self.db.execute("""
            SELECT attempt_no, status FROM workflow_agent_turns ORDER BY attempt_no
        """).fetchall(), [(1, "FAILED"), (2, "STARTED")])

    def test_new_epoch_alone_cannot_authorize_retry(self):
        """即使有新租约，前次结果不明、禁止重试或配置不符时仍不能重放原输入。"""
        current = self.fail_and_reclaim()
        # 模拟接管时看到了不同的上次结论。即使当前租约有效，仍不能重放这些输入。
        for status, retryable, profile in (("UNKNOWN", 0, "local_v1"), ("FAILED", 0, "local_v1"),
                                           ("FAILED", 1, "ds_v1")):
            with self.subTest(status=status, retryable=retryable, profile=profile):
                with self.db:
                    self.db.execute("""
                        UPDATE workflow_agent_turns SET status=?, retryable=?, harness_profile=?
                        WHERE attempt_no=1
                    """, (status, retryable, profile))
                with self.assertRaises(ExecutionConflict):
                    self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 9_001)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (1,))

    def test_gap_in_attempt_numbers_requires_investigation(self):
        """历史尝试编号不连续时停止登记，避免在执行记录有缺口的情况下盲目重试。"""
        self.fail_and_reclaim()
        # 库中只留下序号 2，无法证明缺少的第 1 次有没有成功。不能接着写第 3 次。
        with self.db:
            self.db.execute("UPDATE workflow_agent_turns SET epoch=2, attempt_no=2")
        self.store.claim(self.run_id, self.step.step_id, "C", now=17_000, ttl=8_000)
        current = self.store.get(self.run_id)
        with self.assertRaises(ExecutionConflict):
            self.journal.begin(current.run, current.steps[0], "sdk-C", "重试", lambda: 17_001)
        self.assertEqual(self.db.execute("SELECT attempt_no FROM workflow_agent_turns").fetchall(), [(2,)])


class JournalSchemaTests(JournalFixture):
    def test_success_preserves_invocation_and_binds_only_after_confirmation(self):
        """确认成功前不提前绑定外部会话，完成后沿用登记时的调用编号。"""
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
        """同一租约被两个连接同时登记时，只允许一个连接创建执行尝试。"""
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
        """原尝试已开始时接管者不能重发，原持有人丢失租约后也不能再登记成功。"""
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
        """只有明确可重试的失败才能开始下一次尝试，新旧尝试必须有独立标识。"""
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
        """回执字段彼此矛盾或把不安全的失败标为可重试时，数据库必须拒绝写入。"""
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
        """重新领取只增加租约代次，不自动登记模型调用，也不改变步骤尝试上限。"""
        self.assertEqual((self.step.max_attempts, self.step.next_retry_at), (3, None))
        for change in ("max_attempts=0", "max_attempts=1.5", "next_retry_at=created_at"):
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError), self.db:
                self.db.execute(f"UPDATE workflow_steps SET {change}")
        self.store.claim(self.run_id, self.step.step_id, "B", now=10_000, ttl=8_000)
        self.assertEqual(self.db.execute("SELECT epoch, max_attempts FROM workflow_steps").fetchone(), (2, 3))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))
