"""手写 E3。先用 SDK 替身验证适配器，再接上真实 SDK、引擎与临时 SQLite。"""

import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, create_autospec, patch

from agent_harness.config import load_settings
from agent_harness.contracts import Answer, Call, Message, Model
from agent_harness.harness import AgentHarness, Harness, HarnessResult
from agent_harness.session import SessionManager
from agent_harness.session.sqllite import SQLiteSessionStore
from agent_workflow.workflow.executor import CandidateReader, EngineAgentExecutor
from agent_workflow.workflow.runner import AgentResult
from agent_workflow.workflow.state import WorkflowEvent
from agent_workflow.workflow.store import WorkerStore
from agent_workflow.workflow.worker import DefaultWorkflowRunner
from tests.config_fixture import ConfigTestCase, prepare_session_database
from tests.workflow.process_lab import CANDIDATE, EXECUTE, RUN, claimed


class AdapterTests(unittest.TestCase):
    """只检验 execute 的输入输出和调用顺序。即使 E1、E2 还没写，也能独立练习。"""

    def setUp(self):
        self.harness = create_autospec(Harness, instance=True, spec_set=True)
        self.result = HarnessResult(session_id=RUN.session_id, turn_id="t2", answer="检查完毕")
        self.harness.run.return_value = self.result
        self.reader = create_autospec(CandidateReader, instance=True, spec_set=True)
        self.reader.find.return_value = CANDIDATE
        # 这里只核对路径是否原样传递，测试不会读写这个目录。
        self.workspace = Path("/workspaces/s17")
        self.executor = EngineAgentExecutor(harness=self.harness, workspace=self.workspace, candidates=self.reader)

    def test_forwards_prompt_and_session_then_attaches_verified_candidate(self):
        result = self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.harness.run.assert_called_once_with("检查边界", session_id=RUN.session_id, workspace=self.workspace)
        self.reader.find.assert_called_once_with(RUN, EXECUTE)
        self.assertEqual(result, AgentResult(turn_id="t2", answer="检查完毕", candidate=CANDIDATE))

    def test_no_reader_or_workspace_does_not_turn_text_into_a_commit(self):
        answer = "已提交 " + "a" * 40
        self.harness.run.return_value = replace(self.result, answer=answer)
        result = EngineAgentExecutor(harness=self.harness).execute(RUN, EXECUTE, prompt="修复")
        self.harness.run.assert_called_once_with("修复", session_id=RUN.session_id, workspace=None)
        self.assertEqual(result, AgentResult(turn_id="t2", answer=answer, candidate=None))

    def test_wrong_session_or_blank_turn_stops_before_candidate_lookup(self):
        for invalid in (replace(self.result, session_id="other"), replace(self.result, turn_id="  ")):
            with self.subTest(result=invalid):
                self.harness.run.return_value = invalid
                with self.assertRaises(ValueError):
                    self.executor.execute(RUN, EXECUTE, prompt="检查边界")
                self.reader.find.assert_not_called()

    def test_sdk_failure_is_not_retried_or_reported_as_a_candidate(self):
        self.harness.run.side_effect = TimeoutError("模型超时")
        with self.assertRaises(TimeoutError):
            self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.harness.run.assert_called_once()
        self.reader.find.assert_not_called()


class ExecutorCase(ConfigTestCase):
    def setUp(self):
        super().setUp()
        prepare_session_database(self.db)
        self.model = Mock(spec=Model)
        self.model.meter = None  # 本组关注消息顺序和持久化，保留完整上下文。
        self.reader = create_autospec(CandidateReader, instance=True)
        self.tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", self.tool, description="读取告警边界",
                               parameters={"type": "object", "properties": {}})
        settings = load_settings(self.path)
        session = replace(settings.session, storage="sqlite", database=self.db, auto_save=True)
        self.settings = replace(settings, session=session, context=replace(settings.context, strategy="sliding_window"))
        harness = AgentHarness(settings=self.settings, registry=self.registry, model=self.model)
        self.executor = EngineAgentExecutor(harness=harness, workspace=self.root, candidates=self.reader)

    def saved(self):
        # 另开连接读取，只看已经提交的轮次，不能读到尚在内存中的消息。
        with SQLiteSessionStore(self.db) as store:
            session = store.load(RUN.session_id)
            return session.snapshot() if session is not None else ()


class EngineExecutorTests(ExecutorCase):
    def test_saved_before_candidate_lookup_and_reuses_history(self):
        with SessionManager(self.settings.session).open(RUN.session_id) as session:
            session.append(Message("user", "旧问题", turn_id="t1"))
            session.append(Message("assistant", "旧回答", turn_id="t1"))
        self.model.decide.side_effect = [Call("c1", "read_limit", "{}"), Answer("检查完毕")]

        def read_candidate(run, step):
            # 若 find 在 with 内提前执行，这里只能看到旧的两条消息。
            self.assertEqual(len(self.saved()), 6)
            return CANDIDATE

        self.reader.find.side_effect = read_candidate
        result = self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.reader.find.assert_called_once_with(RUN, EXECUTE)
        self.tool.assert_called_once_with()
        self.sdk.assert_not_called()
        messages = self.saved()
        self.assertEqual([m.text for m in messages], ["旧问题", "旧回答", "检查边界", "{}", "20 GiB", "检查完毕"])
        # 同一次引擎调用里，模型先看到旧历史和新问题，然后再看到工具请求与结果。
        self.assertEqual([c.args[0] for c in self.model.decide.call_args_list],
                         [messages[:3], messages[:5]])
        self.assertTrue(result.turn_id)
        self.assertNotEqual(result.turn_id, "t1")
        self.assertEqual({m.turn_id for m in messages[2:]}, {result.turn_id})
        self.assertEqual((result.answer, result.candidate), ("检查完毕", CANDIDATE))

    def test_answer_without_reader_is_not_a_candidate(self):
        self.model.decide.return_value = Answer("已提交 " + "a" * 40)
        result = replace(self.executor, candidates=None).execute(RUN, EXECUTE, prompt="检查边界")
        self.assertIsNone(result.candidate)
        self.assertEqual(result.turn_id, self.saved()[0].turn_id)
        self.assertEqual(result.answer, self.saved()[-1].text)

    def test_engine_error_skips_save_and_candidate_lookup(self):
        self.model.decide.side_effect = TimeoutError("模型超时")
        with self.assertRaises(TimeoutError):
            self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.assertEqual(self.saved(), ())
        self.reader.find.assert_not_called()

    def test_save_failure_prevents_candidate_lookup(self):
        self.model.decide.return_value = Answer("检查完毕")
        with patch.object(SQLiteSessionStore, "save_turn", side_effect=sqlite3.OperationalError("写入失败")):
            with self.assertRaises(sqlite3.OperationalError):
                self.executor.execute(RUN, EXECUTE, prompt="检查边界")
        self.assertEqual(self.saved(), ())
        self.reader.find.assert_not_called()


class ProcessEngineTests(ExecutorCase):
    def test_answer_without_a_patch_blocks_the_step_but_keeps_the_turn(self):
        # 串联练习。保留真实 _process、_execute、执行器与引擎，截止到返回 StepResult。
        self.model.decide.return_value = Answer("已经修好了")
        self.reader.find.return_value = None
        store = create_autospec(WorkerStore, instance=True)
        runner = DefaultWorkflowRunner(store=store, executor=self.executor, now_ms=lambda: 50)
        result = runner._process(claimed())
        self.model.decide.assert_called_once()
        self.assertEqual(len(self.saved()), 2)
        self.assertIn(RUN.criteria, self.saved()[0].text)
        self.assertEqual(result.turn_id, self.saved()[0].turn_id)
        self.assertIs(result.event, WorkflowEvent.EXECUTION_BLOCKED)
        self.assertIsNone(result.candidate)
        self.assertEqual(store.method_calls, [])
