"""真实工作流和临时 SQLite。替换外部 SDK 边界即可验证路由、事务和异常路径。"""

import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from deepseek_harness import RunResult

from agent_workflow.adapters.deepseek import DeepSeekHarnessExecutor, HarnessFailure
from agent_workflow.bootstrap import create_executor
from agent_workflow.config import load_settings
from agent_workflow.workflow.entities import Candidate, StepStatus
from agent_workflow.workflow.executor import CandidateReader
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.store import StepResult
from agent_workflow.workflow.turn_store import ExecutionConflict
from agent_workflow.workflow.worker import DefaultWorkflowRunner
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


def response(text="完成", reason="completed", session_id="remote-17"):
    return RunResult(session_id=session_id, final_response=text, finish_reason=reason,
                     events=[{"type": "turn/end", "data": {"turn": 7}}], notifications=[])


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        db = self.root / "queue.sqlite3"
        prepare_database(db)
        self.settings = replace(load_settings(), database=db)
        self.profile = replace(self.settings.profile("ds_v1"), home_root=self.root / "home",
                               workspace_root=self.root / "work")
        self.worker = SQLiteWorkerStore(db, profile=self.profile.name)
        self.local = SQLiteWorkerStore(db)
        self.db = self.enterContext(closing(sqlite3.connect(db)))
        self.clock = Mock(return_value=50)
        self.executor = create_executor(self.settings, self.profile, self.clock)
        self.runner = DefaultWorkflowRunner(store=self.worker, executor=self.executor, now_ms=self.clock)
        self.factory = self.enterContext(patch("agent_workflow.adapters.deepseek.DeepSeekHarness", autospec=True))
        self.sdk = self.factory.return_value.__enter__.return_value
        self.session = self.sdk.start_session.return_value
        self.session.id = "remote-17"
        self.session.run.side_effect = [response("preset read-only"), response()]

    def claim(self):
        run_id = submit_task(self.worker, "remote", now=1)
        work = self.runner._claim_one("worker")
        self.assertEqual(work.snapshot.run.run_id, run_id)
        return work

    def test_profile_is_pinned_on_create_and_rechecked_on_claim(self):
        old = submit_task(self.local, "old", now=1)
        new = submit_task(self.worker, "new", now=2)
        # 默认配置切换后，重发旧请求不能给老任务换 SDK。队首是别人负责的任务时跳过。
        self.assertEqual(submit_task(self.worker, "old", now=3), old)
        self.assertEqual(self.local.get(old).run.harness_profile, "local_v1")
        self.assertEqual(self.worker.next_step(now=10).run_id, new)
        self.assertEqual(self.local.next_step(now=10).run_id, old)
        self.assertIsNone(self.worker.claim(old, "execute-1", "A", now=10, ttl=5))
        self.assertIsNone(self.local.claim(new, "execute-1", "B", now=10, ttl=5))
        self.factory.assert_not_called()

    def test_submit_to_worker_persists_turn_before_reporting_no_candidate(self):
        run_id = submit_task(self.worker, "new", now=1)

        def observe(prompt):
            # 即使只读权限已设置成功，在业务回答返回前也只能看到调用意图。
            self.assertIsNone(self.worker.get(run_id).run.external_session_id)
            self.assertEqual(self.db.execute(
                "SELECT status, sdk_session_id FROM workflow_agent_turns"
            ).fetchone(), ("STARTED", self.session.id))
            return response()

        self.session.run.side_effect = observe
        self.assertTrue(self.runner.run_once("A"))
        self.assertFalse(self.runner.run_once("A"))
        self.assertIsInstance(self.executor, DeepSeekHarnessExecutor)
        snapshot = self.worker.get(run_id)
        self.assertEqual(snapshot.run.external_session_id, self.session.id)
        self.assertIs(snapshot.run.status, WorkflowState.BLOCKED)
        self.assertEqual(snapshot.last_seq, 3)
        step, = snapshot.steps
        self.assertIsNone(step.owner)
        self.assertTrue(step.turn_id)
        self.assertNotEqual(step.turn_id, self.session.id)
        self.assertEqual(self.db.execute(
            "SELECT turn_id, status, external_turn, answer_chars FROM workflow_agent_turns"
        ).fetchone(), (step.turn_id, "COMPLETED", 7, 2))
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone())
        self.assertEqual(self.session.run.call_args_list[0].args, ("/permission read-only",))
        self.assertIn(snapshot.run.title, self.session.run.call_args_list[1].args[0])
        self.assertEqual(self.factory.call_args.kwargs["cwd"],
                         str(self.profile.workspace_root / snapshot.run.session_id))
        self.factory.return_value.__exit__.assert_called_once()

    def test_run_once_queues_verification_for_confirmed_candidate(self):
        """从 run_once 单步调试到真实的 finish。只替换 SDK 和 Git 工作区读取器。"""
        run_id = submit_task(self.worker, "patch", now=1)
        reader = Mock(spec=CandidateReader)
        reader.find.return_value = Candidate(
            run_id=run_id, step_id="execute-1", candidate_sha="a" * 40,
            source_branch="agent/test", diff_ref="diff-1", created_at=50,
        )
        executor = replace(self.executor, candidates=reader)
        runner = replace(self.runner, executor=executor)

        self.assertTrue(runner.run_once("A"))
        snapshot = self.worker.get(run_id)
        self.assertIs(snapshot.run.status, WorkflowState.VERIFYING)
        self.assertEqual(snapshot.run.candidate_sha, reader.find.return_value.candidate_sha)
        execute, verify = snapshot.steps
        self.assertIs(execute.status, StepStatus.SUCCEEDED)
        self.assertTrue(execute.turn_id)
        self.assertEqual((verify.step_id, verify.status), ("verify-1", StepStatus.PENDING))
        reader.find.assert_called_once()

    def test_followup_restores_same_session_instead_of_starting_another(self):
        work = self.claim()
        # 模拟一张已经绑定外部会话的卡。恢复时强制只读，不额外创建会话。
        self.db.execute("UPDATE workflow_runs SET external_session_id='remote-17'")
        self.db.commit()
        run = self.worker.get(work.ticket.run_id).run
        remote = self.sdk.resume_session.return_value
        remote.id = "remote-17"
        remote.run.return_value = response()
        result = self.executor.execute(run, work.step, prompt="上次测试没有通过")
        self.sdk.resume_session.assert_called_once_with("remote-17", {"permission_mode": "read-only"})
        self.sdk.start_session.assert_not_called()
        remote.run.assert_called_once_with("上次测试没有通过")
        self.assertEqual(result.answer, "完成")

    def test_rejects_returned_diagnostics_and_refuses_replay(self):
        work = self.claim()
        self.session.run.side_effect = [response(), response("错误信息", "error")]
        with self.assertRaises(HarnessFailure):
            self.executor.execute(work.snapshot.run, work.step, prompt="修复")
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="再来一次")
        self.assertEqual(self.session.run.call_count, 2)
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_expired_during_permission_check_never_sends_task(self):
        work = self.claim()

        def slow_permission(prompt):
            self.clock.return_value = work.ticket.lease_until
            return response()

        self.session.run.side_effect = slow_permission
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="不可发出")
        self.session.run.assert_called_once_with("/permission read-only")

    def test_resume_error_never_opens_a_new_session(self):
        work = self.claim()
        self.db.execute("UPDATE workflow_runs SET external_session_id='remote-17'")
        self.db.commit()
        run = self.worker.get(work.ticket.run_id).run
        self.sdk.resume_session.side_effect = TimeoutError("本机详情不可回显")
        with self.assertRaises(HarnessFailure) as caught:
            self.executor.execute(run, work.step, prompt="检查修复")
        self.assertNotIn("本机详情", str(caught.exception))
        self.sdk.start_session.assert_not_called()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))

    def test_unknown_profile_does_not_fall_back(self):
        with self.assertRaises(ValueError):
            self.settings.profile("removed")
        self.factory.assert_not_called()

    def test_lease_expired_after_call_leaves_unknown_result(self):
        work = self.claim()

        def answer(prompt):
            if not prompt.startswith("/"):
                self.clock.return_value = work.ticket.lease_until
            return response()

        self.session.run.side_effect = answer
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="分析")
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))
        self.assertFalse(self.worker.finish(work.ticket, now=work.ticket.lease_until,
                                           result=StepResult(event=WorkflowEvent.EXECUTION_BLOCKED)))

    def test_permission_failure_prevents_task_input(self):
        task = submit_task(self.worker, "denied", now=1)
        self.session.run.side_effect = [response("敏感诊断", "error")]
        self.assertTrue(self.runner.run_once("worker"))
        self.session.run.assert_called_once_with("/permission read-only")
        step, = self.worker.get(task).steps
        self.assertNotIn("敏感诊断", step.error)
        self.assertIsNone(step.turn_id)
        self.assertIsNone(self.worker.next_step(now=100000))

    def test_wrong_owner_and_native_commands_never_submit_input(self):
        work = self.claim()
        with self.assertRaises(ValueError):
            self.executor.execute(work.snapshot.run, work.step, prompt=" /permission workspace-write")
        self.factory.assert_not_called()
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, replace(work.step, owner="other"), prompt="分析")
        self.session.run.assert_not_called()

    def test_failure_to_write_event_rolls_back_all_step_changes(self):
        work = self.claim()
        result = self.runner._process(work)
        self.db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, '模拟写入失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.worker.finish(work.ticket, result=result, now=55)
        self.assertEqual(self.worker.get(work.ticket.run_id), replace(
            work.snapshot, run=replace(work.snapshot.run, external_session_id=self.session.id)))
        self.db.execute("DROP TRIGGER fail_event")
        self.assertTrue(self.worker.finish(work.ticket, result=result, now=56))
        self.assertFalse(self.worker.finish(work.ticket, result=result, now=57))
        self.assertEqual(self.session.run.call_count, 2)

    def test_no_binding_when_result_belongs_to_another_session(self):
        work = self.claim()
        self.session.run.side_effect = [response("permission"), response(session_id="other")]
        with self.assertRaises(HarnessFailure):
            self.executor.execute(work.snapshot.run, work.step, prompt="检查")
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_binding_failure_also_rolls_back_completed_receipt(self):
        work = self.claim()
        self.db.execute("""CREATE TRIGGER deny_binding BEFORE UPDATE OF external_session_id ON workflow_runs
                           BEGIN SELECT RAISE(ABORT, '模拟映射写入失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.executor.execute(work.snapshot.run, work.step, prompt="检查")
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_one_external_session_cannot_attach_to_two_tasks(self):
        first = self.claim()
        self.executor.execute(first.snapshot.run, first.step, prompt="首次执行")
        submit_task(self.worker, "another", now=2)
        second = self.runner._claim_one("worker")
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(second.snapshot.run, second.step, prompt="不可跨任务继续")
        self.assertIsNone(self.worker.get(second.ticket.run_id).run.external_session_id)
        self.assertEqual(self.session.run.call_count, 2)
