"""先单测 SDK 边界，再用真实引擎与两份临时库验证创建、绑定和恢复。"""

import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, create_autospec, patch
from types import SimpleNamespace

from agent_harness import AgentHarness, FinishReason, Harness, HarnessSession, RunResult, TokenUsage
from agent_harness.config import load_settings
from agent_harness.contracts import Answer, Call, Model
from agent_harness.session.sqllite import SQLiteSessionStore
from agent_harness_sdk.metering import Granularity, UsageRecorder
from agent_harness_sdk.providers.local import LocalAgentClient
from agent_workflow.workflow.execution.executor import CandidateReader, HarnessExecutor
from agent_workflow.workflow.domain.errors import ExecutionInterrupted
from agent_workflow.workflow.execution.contracts import AgentResult, WorkerOutcome
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.persistence.turn_store import ExecutionConflict, ExecutionJournal
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from tests.config_fixture import ConfigTestCase, prepare_session_database
from tests.sqlite_fixture import prepare_database
from tests.workflow.process_lab import CANDIDATE, EXECUTE, RUN
from tests.workflow.test_workflow_lease import submit_task


class AdapterTests(unittest.TestCase):
    """只测试公开 SDK、凭据和候选之间的传递顺序。"""

    def setUp(self):
        self.harness = create_autospec(Harness, instance=True, spec_set=True)
        # 注入与真实配置同形的模型元数据，公共客户端据此识别整轮用量和时间预算。
        self.harness = SimpleNamespace(start_session=self.harness.start_session,
                                       resume_session=self.harness.resume_session,
                                       settings=SimpleNamespace(agent=SimpleNamespace(timeout=30),
                                                                model=SimpleNamespace(provider="demo", model="flash")))
        self.result = RunResult(session_id="sdk-17", turn_id="t2", final_response="检查完毕",
                                finish_reason=FinishReason.COMPLETED)
        self.handle = create_autospec(HarnessSession, instance=True)
        self.handle.id = self.result.session_id
        self.handle.run.return_value = self.result
        self.harness.start_session.return_value = self.handle
        self.harness.resume_session.return_value = self.handle
        self.reader = create_autospec(CandidateReader, instance=True, spec_set=True)
        self.reader.find.return_value = CANDIDATE
        self.workspace = Path("/workspaces/s17")
        self.journal = create_autospec(ExecutionJournal, instance=True)
        self.journal.begin.return_value = "attempt"
        self.journal.complete.return_value = self.result.turn_id
        self.executor = HarnessExecutor(client=LocalAgentClient(profile="local_v1", harness=self.harness), workspace=self.workspace,
                                            candidates=self.reader, journal=self.journal, now_ms=lambda: 50)

    def test_forwards_prompt_and_session_then_attaches_verified_candidate(self):
        """首次执行时将工作区和业务输入交给自研 SDK，登记外部会话并返回独立核实的提交。"""
        result = self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.harness.start_session.assert_called_once_with(workspace=self.workspace)
        self.harness.resume_session.assert_not_called()
        self.handle.run.assert_called_once_with("检查边界")
        self.assertEqual(self.journal.complete.call_args.kwargs["session_id"], "sdk-17")
        self.reader.find.assert_called_once_with(RUN, EXECUTE)
        self.assertEqual(result, AgentResult(turn_id="t2", answer="检查完毕", candidate=CANDIDATE))

    def test_no_reader_or_workspace_does_not_turn_text_into_a_commit(self):
        """恢复会话后即使回答中带有提交信息，缺少 Git 取证也只能返回文本和空候选。"""
        answer = "已提交 " + "a" * 40
        self.handle.run.return_value = replace(self.result, final_response=answer)
        run = replace(RUN, external_session_id="sdk-17")
        result = replace(self.executor, candidates=None, workspace=None).execute(run, EXECUTE, prompt="修复")
        self.harness.resume_session.assert_called_once_with("sdk-17", workspace=None)
        self.harness.start_session.assert_not_called()
        self.assertEqual(result, AgentResult(turn_id="t2", answer=answer, candidate=None))

    def test_local_metering_uses_one_turn_for_multiple_model_calls(self):
        """一轮包含多次模型请求时只登记一份整轮用量，缺少输入拆分时保持未计价。"""
        self.handle.run.return_value = replace(
            self.result, model_calls=4, usage=TokenUsage(input_tokens=13, output_tokens=2, total_tokens=15))
        recorder = create_autospec(UsageRecorder, instance=True)
        harness = SimpleNamespace(start_session=self.harness.start_session,
                                  settings=self.harness.settings)
        self.journal.begin.return_value = "attempt"
        executor = replace(self.executor, recorder=recorder, client=replace(self.executor.client, harness=harness), candidates=None)
        executor.execute(RUN, EXECUTE, prompt="测试整轮计量")
        recorder.record.assert_called_once()
        batch, = recorder.record.call_args.args
        self.assertEqual((batch.invocation_id, batch.granularity, batch.expected_count),
                         ("attempt", Granularity.TURN, 1))
        usage, = batch.records
        self.assertEqual((usage.source_call_id, usage.total_tokens, usage.charge), ("@turn", 15, None))

    def test_wrong_session_or_blank_turn_stops_before_candidate_lookup(self):
        """SDK 返回错误会话或无有效轮次标识时立即中断，不查候选也不确认成功。"""
        for invalid, reason in (
            (replace(self.result, session_id=RUN.session_id), "会话编号"),
            (replace(self.result, turn_id="  "), "轮次编号"),
            (replace(self.result, final_response=""), "最终回答为空"),
            (replace(self.result, finish_reason=FinishReason.TIMEOUT), "timeout"),
        ):
            with self.subTest(result=invalid):
                self.handle.run.return_value = invalid
                with self.assertRaisesRegex(ExecutionInterrupted, reason):
                    self.executor.execute(RUN, EXECUTE, prompt="检查边界")
                self.reader.find.assert_not_called()
                self.journal.complete.assert_not_called()

    def test_sdk_failure_is_not_retried_or_reported_as_a_candidate(self):
        """SDK 超时时只调用一次，保留原始异常链，不能查询候选或写入成功回执。"""
        self.handle.run.side_effect = TimeoutError("模型超时")
        with self.assertRaisesRegex(ExecutionInterrupted, "TimeoutError") as caught:
            self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        self.assertNotIn("模型超时", str(caught.exception))
        self.handle.run.assert_called_once()
        self.reader.find.assert_not_called()
        self.journal.complete.assert_not_called()


class ExecutorCase(ConfigTestCase):
    def setUp(self):
        super().setUp()
        prepare_session_database(self.db)
        self.model = Mock(spec=Model)
        self.model.meter = None
        self.reader = create_autospec(CandidateReader, instance=True)
        self.tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", self.tool, description="读取告警边界",
                               parameters={"type": "object", "properties": {}})
        settings = load_settings(self.path)
        session = replace(settings.session, storage="sqlite", database=self.db, auto_save=True)
        self.settings = replace(settings, session=session, context=replace(settings.context, strategy="sliding_window"))
        harness = AgentHarness(settings=self.settings, registry=self.registry, model=self.model)
        path = self.root / "workflow.sqlite3"
        prepare_database(path)
        self.db_work = self.enterContext(closing(sqlite3.connect(path)))
        self.store = SQLiteWorkerStore(path)
        self.executor = HarnessExecutor(client=LocalAgentClient(profile="local_v1", harness=harness), workspace=self.root, candidates=self.reader,
                                            journal=ExecutionJournal(path), now_ms=lambda: 50)
        self.runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 50)
        self.run_id = submit_task(self.store, "sdk", now=1)
        self.work = self.runner._claim_one("A")
        self.task = self.work.snapshot.run
        self.step = self.work.step

    def saved(self):
        external = self.store.get(self.run_id).run.external_session_id
        with SQLiteSessionStore(self.db) as store:
            self.assertIsNone(store.load(self.task.session_id))
            session = store.load(external) if external else None
            return session.snapshot() if session is not None else ()


class EngineExecutorTests(ExecutorCase):
    def test_saved_before_candidate_lookup_and_reuses_history(self):
        """后续修复复用已保存的历史，新问题和工具往返共用新轮次号，并在核对候选前完成会话保存。"""
        self.model.decide.side_effect = [Answer("旧回答"), Call("c1", "read_limit", "{}"), Answer("检查完毕")]
        first = replace(self.executor, candidates=None).execute(self.task, self.step, prompt="旧问题")
        external = self.store.get(self.run_id).run.external_session_id
        self.assertTrue(external)
        self.assertNotEqual(external, self.task.session_id)
        self.assertEqual(len(self.saved()), 2)

        # 只在测试库模拟进入修复步骤，验收调度仍是独立练习。第二次从数据库重新取任务。
        with self.db_work as db:
            db.execute("""UPDATE workflow_steps SET status='SUCCEEDED', owner=NULL, lease_until=NULL,
                          lease_fraction='000', turn_id=?""", (first.turn_id,))
            db.execute("""INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at)
                          SELECT run_id,'execute-2','EXECUTE',created_at,updated_at FROM workflow_runs""")
        repair = self.runner._claim_one("B")
        candidate = replace(CANDIDATE, run_id=self.run_id, step_id=repair.step.step_id)

        def read_candidate(run, step):
            self.assertEqual(len(self.saved()), 6)
            return candidate

        self.reader.find.side_effect = read_candidate
        # 重建 SDK，证明历史由持久会话恢复，不依赖旧 Python 对象。
        other = replace(self.executor, client=replace(self.executor.client, harness=replace(self.executor.client.harness)))
        result = other.execute(repair.snapshot.run, repair.step, prompt="检查边界")
        self.reader.find.assert_called_once_with(repair.snapshot.run, repair.step)
        self.tool.assert_called_once_with()
        self.sdk.assert_not_called()
        messages = self.saved()
        self.assertEqual([m.text for m in messages], ["旧问题", "旧回答", "检查边界", "{}", "20 GiB", "检查完毕"])
        self.assertEqual([c.args[0] for c in self.model.decide.call_args_list], [messages[:1], messages[:3], messages[:5]])
        self.assertNotEqual(first.turn_id, result.turn_id)
        self.assertEqual({m.turn_id for m in messages[2:]}, {result.turn_id})
        self.assertEqual((result.answer, result.candidate), ("检查完毕", candidate))
        self.assertEqual(self.db_work.execute(
            "SELECT step_id, sdk_session_id, turn_id FROM workflow_agent_turns ORDER BY step_id"
        ).fetchall(), [("execute-1", external, first.turn_id), ("execute-2", external, result.turn_id)])

    def test_answer_without_reader_is_not_a_candidate(self):
        """未提供候选读取器时仍保留回答和轮次号，不能把文本回复当成可验收的提交。"""
        self.model.decide.return_value = Answer("已提交 " + "a" * 40)
        result = replace(self.executor, candidates=None).execute(self.task, self.step, prompt="检查边界")
        self.assertIsNone(result.candidate)
        self.assertEqual(result.turn_id, self.saved()[0].turn_id)
        self.assertEqual(result.answer, self.saved()[-1].text)

    def test_engine_error_skips_save_and_candidate_lookup(self):
        """引擎执行异常时不绑定会话、不查询候选，同一尝试也不能再次调用模型。"""
        self.model.decide.side_effect = TimeoutError("模型超时")
        with self.assertRaises(ExecutionInterrupted):
            self.executor.execute(self.task, self.step, prompt="检查边界")
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(self.task, self.step, prompt="不得重复发送")
        self.model.decide.assert_called_once()
        self.assertIsNone(self.store.get(self.run_id).run.external_session_id)
        self.reader.find.assert_not_called()

    def test_save_failure_prevents_candidate_lookup(self):
        """保存会话失败时保留已开始的尝试，不绑定外部会话或继续确认候选。"""
        self.model.decide.return_value = Answer("检查完毕")
        with patch.object(SQLiteSessionStore, "save_turn", side_effect=sqlite3.OperationalError("写入失败")):
            with self.assertRaises(ExecutionInterrupted):
                self.executor.execute(self.task, self.step, prompt="检查边界")
        self.assertIsNone(self.store.get(self.run_id).run.external_session_id)
        self.assertEqual(self.db_work.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))
        self.reader.find.assert_not_called()

    def test_missing_bound_session_does_not_fall_back_to_fresh_context(self):
        """已绑定的外部会话丢失时中断，保留原绑定且不使用空历史重新提问。"""
        with self.db_work as db:
            db.execute("UPDATE workflow_runs SET external_session_id='missing'")
        run = self.store.get(self.run_id).run
        with self.assertRaises(ExecutionInterrupted):
            self.executor.execute(run, self.step, prompt="继续")
        self.model.decide.assert_not_called()
        self.assertEqual(self.store.get(self.run_id).run.external_session_id, "missing")


class ProcessEngineTests(ExecutorCase):
    def test_local_receipt_can_be_adopted_without_running_the_engine_twice(self):
        """接管者重新核对候选后可采纳原本地回执，沿用原轮次且只执行一次模型决策。"""
        # 真实引擎已保存两条消息，但 A 在提交工作流结果前退出。B 只读核对同一个 SHA。
        self.model.decide.return_value = Answer("完成")
        self.reader.find.return_value = replace(CANDIDATE, run_id=self.run_id)
        first = self.runner._process(self.work)
        runner_b = replace(self.runner, now_ms=lambda: self.work.ticket.lease_until)
        self.assertIs(runner_b.run_once("B"), WorkerOutcome.COMPLETED)
        self.assertEqual(self.store.get(self.run_id).steps[0].turn_id, first.turn_id)
        self.assertEqual(self.reader.find.call_count, 2)
        self.model.decide.assert_called_once()
        # 开发完成时已为测试 Agent 解绑，仍可通过开发尝试的会话号核对原文。
        self.assertIsNone(self.store.get(self.run_id).run.external_session_id)
        (external,) = self.db_work.execute(
            "SELECT sdk_session_id FROM workflow_agent_turns WHERE run_id=? AND step_id='execute-1'",
            (self.run_id,),
        ).fetchone()
        with SQLiteSessionStore(self.db) as store:
            messages = store.load(external).snapshot()
            self.assertEqual(len(messages), 2)
            self.assertEqual({m.turn_id for m in messages}, {first.turn_id})

    def test_git_read_failure_keeps_sdk_receipt_without_approval_to_replay(self):
        """Git 取证失败仍保留 SDK 完成回执，接管时缺少可靠候选便暂停，不重复执行。"""
        self.model.decide.return_value = Answer("已完成")
        self.reader.find.side_effect = OSError("无法读取工作区")
        with self.assertRaisesRegex(OSError, "无法读取工作区"):
            self.runner._process(self.work)
        attempt = self.executor.journal.latest(self.run_id, self.step.step_id)
        self.assertEqual((attempt.status, attempt.result_ref), ("COMPLETED", None))
        runner_b = replace(self.runner, now_ms=lambda: self.work.ticket.lease_until)
        self.assertIs(runner_b.run_once("B"), WorkerOutcome.PAUSED)
        self.model.decide.assert_called_once()

    def test_answer_without_a_patch_blocks_the_step_but_keeps_the_turn(self):
        """模型有回答但没有代码补丁时保留本轮消息，将执行步骤标为受阻。"""
        self.model.decide.return_value = Answer("已经修好了")
        self.reader.find.return_value = None
        result = self.runner._process(self.work)
        self.model.decide.assert_called_once()
        self.assertEqual(len(self.saved()), 2)
        self.assertIn(self.task.criteria, self.saved()[0].text)
        self.assertEqual(result.turn_id, self.saved()[0].turn_id)
        self.assertIs(result.event, WorkflowEvent.EXECUTION_BLOCKED)
        self.assertTrue(self.store.finish(self.work.ticket, now=52, result=result))
