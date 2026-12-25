"""手写练习 E。用真实引擎和临时 SQLite 检查执行器，不请求外部模型或操作 Git。

先完成 TurnIdTests，再跑 EngineExecutorTests。两组都通过后再跑最后的串联测试。
"""

import sqlite3
import unittest
from dataclasses import replace
from unittest.mock import Mock, create_autospec, patch

from agent_core.config import load_settings
from agent_core.contracts import Answer, Call, Message, Model
from agent_core.session import SessionManager
from agent_core.session.sqllite import SQLiteSessionStore
from agent_core.workflow.executor import CandidateReader, EngineAgentExecutor
from agent_core.workflow.state import WorkflowEvent
from agent_core.workflow.store import WorkerStore
from agent_core.workflow.worker import DefaultWorkflowRunner
from tests.config_fixture import ConfigTestCase
from tests.sqlite_fixture import prepare_database
from tests.workflow.process_lab import CANDIDATE, EXECUTE, RUN, claimed


class TurnIdTests(unittest.TestCase):
    def test_only_the_new_turn_counts(self):
        session = SessionManager.new(RUN.session_id)
        session.append(Message("user", "旧问题", turn_id="t1"))
        session.append(Message("assistant", "旧回答", turn_id="t1"))
        start = session.message_count
        session.append(Message("user", "检查边界", turn_id="t2"))
        session.append(Message("assistant", "{}", call_id="c1", tool_name="read_limit", turn_id="t2"))
        session.append(Message("tool", "20 GiB", call_id="c1", tool_name="read_limit", turn_id="t2"))
        session.append(Message("assistant", "检查完毕", turn_id="t2"))
        self.assertEqual(EngineAgentExecutor._turn_id(session, start=start), "t2")

    def test_incomplete_or_mixed_messages_are_rejected(self):
        # 读取轮次时就拒绝不完整的消息，不能靠生成新 UUID 填补缺失的证据。
        user = Message("user", "问题", turn_id="t2")
        answer = Message("assistant", "回答", turn_id="t2")
        request = Message("assistant", "{}", call_id="c1", tool_name="read_limit", turn_id="t2")
        for messages in (
            (), (user,), (answer, answer), (user, request),
            (replace(user, turn_id=None), replace(answer, turn_id=None)),
            (user, replace(answer, turn_id="t3")),
            (user, request, Message("tool", "20", call_id="c2", tool_name="read_limit", turn_id="t2"), answer),
        ):
            with self.subTest(messages=messages):
                session = SessionManager.new(RUN.session_id)
                for message in messages:
                    session.append(message)
                with self.assertRaises(ValueError):
                    EngineAgentExecutor._turn_id(session, start=0)


class ExecutorCase(ConfigTestCase):
    def setUp(self):
        super().setUp()
        prepare_database(self.db)
        self.model = Mock(spec=Model)
        self.model.meter = None  # 本组关注消息顺序和持久化，保留完整上下文。
        self.reader = create_autospec(CandidateReader, instance=True)
        self.tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", self.tool, description="读取告警边界",
                               parameters={"type": "object", "properties": {}})
        self.executor = EngineAgentExecutor(settings=load_settings(self.path), registry=self.registry,
                                            model=self.model, candidates=self.reader)

    def saved(self):
        # 另开连接读取，只看已经提交的轮次，不能读到尚在内存中的消息。
        with SQLiteSessionStore(self.db) as store:
            session = store.load(RUN.session_id)
            return session.snapshot() if session is not None else ()


class EngineExecutorTests(ExecutorCase):
    def test_saved_before_candidate_lookup_and_reuses_history(self):
        with SessionManager(self.executor.settings.session).open(RUN.session_id) as session:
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
