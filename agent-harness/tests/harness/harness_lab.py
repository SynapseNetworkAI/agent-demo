"""手写 E1、E2。逐组运行，使用真实引擎和临时 SQLite，无需 Worker 或外部模型。"""

import sqlite3
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from agent_harness.config import load_settings
from agent_harness.context import ContextManager
from agent_harness.contracts import Answer, Call, Message, Model
from agent_harness.harness import AgentHarness, HarnessResult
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
        self.assertEqual(AgentHarness._turn_id(session, start=start), "t2")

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
                    AgentHarness._turn_id(session, start=0)


class HarnessRunTests(ConfigTestCase):
    """E2 从调用方观察 SDK。每个测试使用自己的数据库，绝不访问项目的真实会话。"""

    def setUp(self):
        super().setUp()
        prepare_database(self.db)
        self.model = Mock(spec=Model)
        self.model.meter = None  # 让 ContextManager 保留全量消息，便于核对两轮输入。
        self.harness = AgentHarness(settings=load_settings(self.path), registry=self.registry, model=self.model)

    def saved(self, session_id="s17"):
        # 从新连接读取。若 SDK 在退出会话前就交付结果，这里读不到新增消息。
        with SQLiteSessionStore(self.db) as store:
            session = store.load(session_id)
            return () if session is None else session.snapshot()

    def test_reuses_session_but_starts_a_new_turn_for_each_question(self):
        self.model.decide.side_effect = [Answer("第一答"), Answer("第二答")]
        first = self.harness.run("第一问", session_id="s17")
        self.assertEqual([m.text for m in self.saved()], ["第一问", "第一答"])
        second = self.harness.run("第二问", session_id="s17")
        messages = self.saved()
        self.assertEqual([m.text for m in messages], ["第一问", "第一答", "第二问", "第二答"])
        self.assertEqual(first, HarnessResult(session_id="s17", turn_id=messages[0].turn_id, answer="第一答"))
        self.assertEqual(second, HarnessResult(session_id="s17", turn_id=messages[2].turn_id, answer="第二答"))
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
            result = self.harness.run("检查边界", session_id="s17", workspace=self.root)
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
            result = harness.run("检查边界", session_id="s17")
        create.assert_called_once_with(harness.settings.model, self.registry)
        self.assertEqual(result.answer, "完成")

    def test_configured_step_limit_overrides_the_engine_default(self):
        # engine.run 默认最多决策 8 次。这里需要 8 次工具请求和第 9 次最终回答。
        # 若 SDK 漏传 settings.agent.max_steps，引擎将在第 8 次拒绝执行工具。
        self.write_config(steps=9)
        harness = replace(self.harness, settings=load_settings(self.path))
        tool = Mock(return_value="20 GiB")
        self.registry.register("read_limit", tool, description="读取边界", parameters={"type": "object"})
        calls = [Call(f"c{i}", "read_limit", "{}") for i in range(8)]
        self.model.decide.side_effect = [*calls, Answer("检查完毕")]
        result = harness.run("检查边界", session_id="s17")
        self.assertEqual(result.answer, "检查完毕")
        self.assertEqual(self.model.decide.call_count, 9)
        self.assertEqual(tool.call_count, 8)
        self.assertEqual(len(self.saved()), 18)  # 提问 + 8 对工具消息 + 回答

    def test_configured_timeout_discards_the_late_answer(self):
        # 临时配置的 agent.timeout 为 10 秒。让引擎时钟在模型返回时前进 11 秒，无需真实等待。
        with patch("agent_harness.engine.monotonic", return_value=100) as clock:
            def late_answer(history):
                clock.return_value = 111
                return Answer("迟到的回答")

            self.model.decide.side_effect = late_answer
            with self.assertRaises(TimeoutError):
                self.harness.run("检查边界", session_id="s17")
        self.model.decide.assert_called_once()
        self.assertEqual(self.saved(), ())

    def test_failed_followup_keeps_only_the_previously_saved_turn(self):
        self.model.decide.side_effect = [Answer("第一答"), TimeoutError("模型超时")]
        self.harness.run("第一问", session_id="s17")
        committed = self.saved()
        with self.assertRaises(TimeoutError):
            self.harness.run("第二问", session_id="s17")
        self.assertEqual(self.saved(), committed)

    def test_invalid_turn_is_rejected_before_auto_save(self):
        # 用一个本来能够保存的完整回答模拟校验失败，确保校验发生在 with 内。
        self.model.decide.return_value = Answer("完成")
        with patch.object(AgentHarness, "_turn_id", side_effect=ValueError("轮次不完整")):
            with self.assertRaisesRegex(ValueError, "轮次不完整"):
                self.harness.run("检查边界", session_id="s17")
        self.assertEqual(self.saved(), ())

    def test_failed_save_cannot_return_a_successful_result(self):
        self.model.decide.return_value = Answer("完成")
        with patch.object(SQLiteSessionStore, "save_turn", side_effect=sqlite3.OperationalError("写入失败")):
            with self.assertRaises(sqlite3.OperationalError):
                self.harness.run("检查边界", session_id="s17")
        self.assertEqual(self.saved(), ())
