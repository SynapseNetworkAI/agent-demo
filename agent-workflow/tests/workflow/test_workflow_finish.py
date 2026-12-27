"""第 06 题 · 使用临时 SQLite 验证完成执行步骤的事务，不请求模型或修改真实队列。"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_workflow.database import open_database
from agent_workflow.workflow.domain.entities import Candidate, StepKind, StepPurpose, StepStatus
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class FinishTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        prepare_database(self.path)
        self.db = self.enterContext(closing(open_database(self.path)))
        self.store = SQLiteWorkerStore(self.path)
        self.run_id = submit_task(self.store, "finish", now=1000)
        self.ticket = self.store.claim(self.run_id, "execute-1", "A", now=2000, ttl=3001)
        self.candidate = Candidate(
            run_id=self.run_id, step_id="execute-1", candidate_sha="a" * 40,
            source_branch="agent/test", diff_ref="diff-1", created_at=3000,
        )
        self.result = StepResult(event=WorkflowEvent.PATCH_READY, turn_id="t1", candidate=self.candidate)

    def confirm_turn(self, result):
        """模拟 SDK 返回成功。使用和两个适配器相同的日志，先确认轮次再调用 finish。"""
        snapshot = self.store.get(self.run_id)
        step = snapshot.steps[-1]
        journal = ExecutionJournal(self.path)
        session = "sdk-" + step.step_id
        invocation = journal.begin(snapshot.run, step, session, "修复告警", lambda: result.candidate.created_at)
        journal.complete(snapshot.run, step, invocation, session_id=session, turn_id=result.turn_id,
                         answer="已完成", clock=lambda: result.candidate.created_at)

    def test_patch_ready_completes_develop_and_queues_tests(self):
        """在 finish 前后分别查看快照。完成开发只安排测试 Agent，验收在测试提交后运行。"""
        self.confirm_turn(self.result)
        before = self.store.get(self.run_id)
        self.assertTrue(self.store.finish(self.ticket, now=4000, result=self.result))
        after = self.store.get(self.run_id)

        self.assertEqual(after.run, replace(before.run, status=WorkflowState.EXECUTING, version=3, external_session_id=None,
                                            candidate_sha=self.candidate.candidate_sha, updated_at=4000))
        self.assertEqual(after.candidate, self.candidate)
        execute, write = after.steps
        self.assertEqual(execute, replace(before.steps[0], status=StepStatus.SUCCEEDED, turn_id="t1",
                                          owner=None, lease_until=None, updated_at=4000))
        self.assertEqual((write.step_id, write.kind, write.status, write.epoch),
                         ("execute-2", StepKind.EXECUTE, StepStatus.PENDING, 0))
        self.assertIsNone(write.turn_id)
        self.assertIs(write.purpose, StepPurpose.WRITE_TESTS)
        self.assertEqual(self.store.next_step(now=6000), write)
        events = self.store.events(self.run_id, after_seq=0, limit=10)
        self.assertEqual([(e.seq, e.event_type, e.run_version) for e in events],
                         [(1, "SUBMITTED", 1), (2, "CLAIMED", 2), (3, "CODE_READY", 3)])
        self.assertFalse(self.store.finish(self.ticket, now=4001, result=self.result))
        self.assertEqual(self.store.get(self.run_id), after)

    def test_stale_or_expired_ticket_cannot_publish_a_candidate(self):
        """过期或已被替换的票据不能把原 Worker 的候选提交登记到任务中。"""
        self.confirm_turn(self.result)
        before = self.store.get(self.run_id)
        for change in (dict(owner="B"), dict(epoch=2), dict(run_version=1), dict(lease_until=5002)):
            with self.subTest(change=change):
                self.assertFalse(self.store.finish(replace(self.ticket, **change), now=4000, result=self.result))
        # 同一秒内，恰好到期时失效，提前 1 毫秒仍有效。
        self.assertFalse(self.store.finish(self.ticket, now=5001, result=self.result))
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertTrue(self.store.finish(self.ticket, now=5000, result=self.result))

    def test_patch_needs_a_confirmed_turn_for_this_execution(self):
        """提交代码候选必须有本次执行已确认的轮次凭据，不能借用其他步骤的回执。"""
        with self.assertRaisesRegex(ValueError, "轮次凭据"):
            self.store.finish(self.ticket, now=4000, result=self.result)
        self.confirm_turn(self.result)
        with self.db:
            self.db.execute("UPDATE workflow_agent_turns SET sdk_session_id='another-session'")
        with self.assertRaisesRegex(ValueError, "轮次凭据"):
            self.store.finish(self.ticket, now=4000, result=self.result)
        self.assertIsNone(self.store.get(self.run_id).candidate)

    def test_invalid_evidence_cannot_advance_the_task(self):
        """无效的候选或执行证据不能推进任务状态，也不能产生后续步骤。"""
        self.confirm_turn(self.result)
        before = self.store.get(self.run_id)
        for invalid in (
            replace(self.result, turn_id=None), replace(self.result, turn_id="other"),
            replace(self.result, candidate=None), replace(self.result, error="冲突"),
            replace(self.result, candidate=replace(self.candidate, run_id=self.run_id + 1)),
            replace(self.result, candidate=replace(self.candidate, step_id="execute-2")),
            replace(self.result, candidate=replace(self.candidate, candidate_sha="abc123")),
            replace(self.result, candidate=replace(self.candidate, diff_ref=" ")),
            replace(self.result, event=WorkflowEvent.VERIFIED),
            replace(self.result, event=WorkflowEvent.EXECUTION_BLOCKED),
        ):
            with self.subTest(result=invalid), self.assertRaises(ValueError):
                self.store.finish(self.ticket, now=4000, result=invalid)
        self.assertEqual(self.store.get(self.run_id), before)

    def test_concurrent_finish_only_one_commits(self):
        """两个持有人同时尝试完成同一步骤时，仅允许一份结果提交成功。"""
        self.confirm_turn(self.result)
        barrier = Barrier(2)

        def finish():
            # 每次 finish 独立打开连接。两个线程使用同一张仍有效的票据。
            barrier.wait(timeout=5)
            return self.store.finish(self.ticket, now=4000, result=self.result)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(finish) for _ in range(2)]
            self.assertCountEqual([job.result() for job in futures], [True, False])
        after = self.store.get(self.run_id)
        self.assertEqual((after.run.version, after.last_seq, len(after.steps)), (3, 3, 2))

    def test_event_failure_rolls_back_candidate_and_next_step(self):
        """写入完成事件失败时，新增候选和下一步调度都必须回滚。"""
        self.confirm_turn(self.result)
        before = self.store.get(self.run_id)
        # 故意让最后一条 SQL 失败，前面已经成功的 INSERT 和 UPDATE 都应撤销。
        self.db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, '模拟事件写入失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finish(self.ticket, now=4000, result=self.result)
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_candidates").fetchone()[0], 0)
        self.db.execute("DROP TRIGGER fail_event")
        self.assertTrue(self.store.finish(self.ticket, now=4001, result=self.result))

    def test_repair_keeps_previous_candidate_and_does_not_spend_another_retry(self):
        """修复产生新候选后保留旧版本记录，完成修复本身不重复扣减修复机会。"""
        self.confirm_turn(self.result)
        self.store.finish(self.ticket, now=4000, result=self.result)
        # 单测只关注修复事务。将后续步骤设置为已扣减预算的修复，完整流程由交付集成测试覆盖。
        with self.db:
            self.db.execute("UPDATE workflow_steps SET purpose='REPAIR' WHERE step_id='execute-2'")
            self.db.execute("UPDATE workflow_runs SET retries_left=0, version=5")
        ticket = self.store.claim(self.run_id, "execute-2", "B", now=6000, ttl=3000)
        repair = replace(self.candidate, step_id="execute-2", candidate_sha="b" * 64, created_at=7000)
        result = replace(self.result, turn_id="t2", candidate=repair)
        self.confirm_turn(result)
        self.assertTrue(self.store.finish(ticket, now=8000, result=result))
        after = self.store.get(self.run_id)
        self.assertEqual((after.candidate, after.run.retries_left, after.steps[-1].step_id),
                         (repair, 0, "verify-1"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_candidates").fetchone()[0], 2)
