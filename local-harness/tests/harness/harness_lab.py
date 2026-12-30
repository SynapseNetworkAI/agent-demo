"""SDK 单轮和恢复回归。逐组运行，使用真实引擎和临时 SQLite，无需 Worker 或外部模型。"""

import sqlite3
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from agent_harness.config import load_settings
from agent_harness.context import ContextManager
from agent_harness.contracts import Answer, Call, Message, Model
from agent_harness import AgentHarness, FinishReason, HarnessError, SessionNotFound
from agent_harness.session.store import validate_turn
from agent_harness.session import SessionManager
from agent_harness.session.sqllite import SQLiteSessionStore
from tests.config_fixture import ConfigTestCase
from tests.sqlite_fixture import prepare_database


class TurnIdTests(unittest.TestCase):
    """E1 只使用内存消息。先学会定位新增片段，再接模型和数据库。"""

    def test_only_the_new_turn_counts(self):
        session = SessionManager.new("s17")
        session.append(Message("user", "旧问题", turn_id="t1"))
        session.append(Message("assistant", "旧回答", turn_id="t1"))
        start = session.message_count
        session.append(Message("user", "检查边界", turn_id="t2"))
        session.append(Message("assistant", "{}", call_id="c1", tool_name="read_limit", turn_id="t2"))
        session.append(Message("tool", "20 GiB", call_id="c1", tool_name="read_limit", turn_id="t2"))
        session.append(Message("assistant", "检查完毕", turn_id="t2"))
        validate_turn("t2", session.snapshot(start))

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
                session = SessionManager.new("s17")
                for message in messages:
                    session.append(message)
                with self.assertRaises(ValueError):
                    validate_turn("t2", session.snapshot())


class HarnessRunTests(ConfigTestCase):
    """E2 从调用方观察 SDK。每个测试使用自己的数据库，绝不访问项目的真实会话。"""

    def setUp(self):
        super().setUp()
        prepare_database(self.db)
        self.model = Mock(spec=Model)
        self.model.meter = None  # 让 ContextManager 保留全量消息，便于核对两轮输入。
        self.harness = AgentHarness(settings=load_settings(self.path), registry=self.registry, model=self.model)

        self.handle = self.harness.start_session(workspace=self.root)

    def saved(self, session_id=None):
        # 从新连接读取。若 SDK 在退出会话前就交付结果，这里读不到新增消息。
        with SQLiteSessionStore(self.db) as store:
            session = store.load(session_id or self.handle.id)
            return () if session is None else session.snapshot()

    def test_reuses_session_but_starts_a_new_turn_for_each_question(self):
        self.model.decide.side_effect = [Answer("第一答"), Answer("第二答")]
        first = self.handle.run("第一问")
        self.assertEqual([m.text for m in self.saved()], ["第一问", "第一答"])
        second = self.harness.resume_session(self.handle.id).run("第二问")
        messages = self.saved()
        self.assertEqual([m.text for m in messages], ["第一问", "第一答", "第二问", "第二答"])
        self.assertEqual((first.session_id, first.turn_id, first.final_response), (self.handle.id, messages[0].turn_id, "第一答"))
        self.assertEqual((second.session_id, second.turn_id, second.final_response), (first.session_id, messages[2].turn_id, "第二答"))
        self.assertNotEqual(first.turn_id, second.turn_id)
        self.assertEqual(self.model.decide.call_args.args[0], messages[:3])
        self.sdk.assert_not_called()  # 使用注入的模型，无需供应商客户端。

    def test_one_turn_can_contain_multiple_model_decisions(self):
        # 一次 run、两次 decide、四条消息。工具结果必须参与第二次决策。
        tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", tool, description="读取边界", parameters={"type": "object"})
        self.model.decide.side_effect = [Call("c1", "read_limit", "{}"), Answer("检查完毕")]
        # 保留真正的 build 行为，同时观察每次 decide 前是否都重新构建了输入。
        with patch.object(ContextManager, "build", autospec=True, side_effect=ContextManager.build) as build:
            result = self.handle.run("检查边界")
        self.assertIs(result.finish_reason, FinishReason.COMPLETED)
        self.assertEqual((result.model_calls, result.tool_calls), (2, 1))
        self.assertIsNone(result.usage)
        self.assertGreaterEqual(result.duration_ms, 0)
        self.assertEqual(build.call_count, 2)
        self.assertIs(build.call_args_list[0].args[0], build.call_args_list[1].args[0])
        messages = self.saved()
        self.assertEqual([m.role for m in messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual([m.text for m in messages], ["检查边界", "{}", "20 GiB", "检查完毕"])
        self.assertEqual([c.args[0] for c in self.model.decide.call_args_list], [messages[:1], messages[:3]])
        self.assertTrue(result.turn_id)
        self.assertEqual({m.turn_id for m in messages}, {result.turn_id})
        tool.assert_called_once_with()

    def test_model_is_created_from_the_supplied_configuration_when_needed(self):
        # 只替换配置选中的适配器构造器，保留真实工厂。测试不依赖 SDK 内如何导入工厂。
        self.model.decide.return_value = Answer("完成")
        with patch("agent_harness.models.deepseek.DeepSeekModel", return_value=self.model) as create:
            harness = replace(self.harness, model=None)
            create.assert_not_called()
            result = harness.run("检查边界")
        create.assert_called_once_with(harness.settings.model, self.registry)
        self.assertEqual(result.final_response, "完成")

    def test_configured_step_limit_overrides_the_engine_default(self):
        # engine.run 默认最多决策 8 次。这里需要 8 次工具请求和第 9 次最终回答。
        # 若 SDK 漏传 settings.agent.max_steps，引擎将在第 8 次拒绝执行工具。
        self.write_config(steps=9)
        harness = replace(self.harness, settings=load_settings(self.path))
        tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", tool, description="读取边界", parameters={"type": "object"})
        calls = [Call(f"c{i}", "read_limit", "{}") for i in range(8)]
        self.model.decide.side_effect = [*calls, Answer("检查完毕")]
        result = harness.run("检查边界")
        self.assertEqual(result.final_response, "检查完毕")
        self.assertEqual(self.model.decide.call_count, 9)
        self.assertEqual(tool.call_count, 8)
        self.assertEqual(len(self.saved(result.session_id)), 18)  # 提问 + 8 对工具消息 + 回答

    def test_configured_timeout_discards_the_late_answer(self):
        # 临时配置的 agent.timeout 为 10 秒。让引擎时钟在模型返回时前进 11 秒，无需真实等待。
        with patch("agent_harness.engine.monotonic", return_value=100) as clock:
            def late_answer(history):
                clock.return_value = 111
                return Answer("迟到的回答")

            self.model.decide.side_effect = late_answer
            result = self.handle.run("检查边界")
            self.assertIs(result.finish_reason, FinishReason.TIMEOUT)
            self.assertEqual(result.final_response, "")
        self.model.decide.assert_called_once()
        self.assertEqual(self.saved(), ())

    def test_failed_followup_keeps_only_the_previously_saved_turn(self):
        self.model.decide.side_effect = [Answer("第一答"), TimeoutError("模型超时")]
        self.handle.run("第一问")
        committed = self.saved()
        with self.assertRaises(HarnessError):
            self.harness.resume_session(self.handle.id).run("第二问")
        self.assertEqual(self.saved(), committed)

    def test_invalid_turn_is_rejected_before_auto_save(self):
        # 用一个本来能够保存的完整回答模拟校验失败，确保校验发生在 with 内。
        self.model.decide.return_value = Answer("完成")
        with patch("agent_harness.harness.session.validate_turn", side_effect=ValueError("轮次不完整")):
            with self.assertRaises(HarnessError):
                self.handle.run("检查边界")
        self.assertEqual(self.saved(), ())

    def test_failed_save_cannot_return_a_successful_result(self):
        self.model.decide.return_value = Answer("完成")
        with patch.object(SQLiteSessionStore, "save_turn", side_effect=sqlite3.OperationalError("写入失败")):
            with self.assertRaises(HarnessError):
                self.handle.run("检查边界")
        self.assertEqual(self.saved(), ())

    def test_blank_response_cannot_create_a_saved_session(self):
        self.model.decide.return_value = Answer("  ")
        with self.assertRaises(HarnessError):
            self.handle.run("第一次提问")
        self.assertEqual(self.saved(), ())

    def test_empty_session_row_cannot_be_resumed_as_a_new_conversation(self):
        # 只剩会话行时，后续输入不能在没有上轮历史的情况下发给模型。
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO sessions(session_id) VALUES (?)", ("empty",))
        db.close()
        with self.assertRaises(SessionNotFound):
            self.harness.resume_session("empty").run("接着上轮执行")
        self.model.decide.assert_not_called()

    def test_missing_session_does_not_create_a_new_history(self):
        with self.assertRaises(SessionNotFound):
            self.harness.resume_session("unknown").run("追问")
        self.model.decide.assert_not_called()
        self.assertEqual(self.saved("unknown"), ())

    def test_limit_rolls_back_and_never_executes_last_tool(self):
        self.model.decide.return_value = Call("last", "get_disk_space", "{}")
        settings = self.harness.settings
        harness = replace(self.harness, settings=replace(settings, agent=replace(settings.agent, max_steps=1)))
        result = harness.run("检查边界")
        self.assertIs(result.finish_reason, FinishReason.MAX_STEPS)
        self.assertEqual((result.model_calls, result.tool_calls), (1, 0))
        self.assertEqual(self.saved(result.session_id), ())

    def test_memory_session_keeps_only_its_own_successful_history(self):
        self.write_config(storage='"memory"')
        client = replace(self.harness, settings=load_settings(self.path))
        handle = client.start_session()
        self.model.decide.side_effect = [Answer("一"), RuntimeError("中断"), Answer("二")]
        handle.run("第一问")
        with self.assertRaises(HarnessError):
            handle.run("失败的提问")
        handle.run("第二问")
        history = self.model.decide.call_args.args[0]
        self.assertEqual([m.text for m in history], ["第一问", "一", "第二问"])
        self.assertNotEqual(handle.id, client.start_session().id)
        with self.assertRaises(SessionNotFound):
            client.resume_session(handle.id)

    def test_usage_is_scoped_to_one_input(self):
        from agent_harness import TokenUsage
        from agent_harness.harness.usage import record_usage

        def decide(history):
            record_usage(TokenUsage(input_tokens=2, output_tokens=1, total_tokens=3))
            return Call("c1", "read_limit", "{}") if len(history) == 1 else Answer("完成")

        self.registry.register("read_limit", Mock(return_value="20"), description="读取", parameters={})
        self.model.decide.side_effect = decide
        self.assertEqual(self.handle.run("第一问").usage, TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6))
        self.assertEqual(self.handle.run("第二问").usage.total_tokens, 3)
