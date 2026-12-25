"""验证 run 的决策循环、历史消息和工具调用约束。"""

import unittest
from unittest.mock import Mock, patch

from agent_harness.contracts import Answer, Call, Message
from agent_harness.engine import run
from agent_harness import FinishReason
from agent_harness.session.in_memory import InMemorySession


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.tool = Mock(return_value="5")
        self.tools = {"add": self.tool}
        self.call = Call("c1", "add", '{"a":2,"b":3}')
        self.enterContext(patch("builtins.print"))

    @patch("agent_harness.engine.uuid4", return_value="turn-1")
    def test_arguments_and_history(self, new_id):
        self.model.decide.side_effect = [self.call, Answer("结果是 5")]
        result = run("计算", self.model, self.tools, max_steps=2)
        self.assertEqual((result.turn_id, result.answer), ("turn-1", "结果是 5"))
        self.assertIs(result.finish_reason, FinishReason.COMPLETED)
        self.assertEqual((result.model_calls, result.tool_calls), (2, 1))
        # 模型决策两次，只在进入本轮时生成一次 ID。
        new_id.assert_called_once_with()
        self.tool.assert_called_once_with(a=2, b=3)
        self.model.decide.assert_called_with((
            Message("user", "计算", turn_id="turn-1"),
            Message("assistant", self.call.arguments_json, "c1", "add", turn_id="turn-1"),
            Message("tool", "5", "c1", "add", turn_id="turn-1"),
        ))

    def test_repeated_prompt_starts_a_new_turn_in_the_same_session(self):
        session = InMemorySession("study")
        system = Message("system", "使用中文回答")
        session.append(system)
        self.model.decide.return_value = Answer("你好！")
        run("你好", self.model, {}, session=session)
        before = session.snapshot()
        run("你好", self.model, {}, session=session)

        # 同一个会话对象连续提问，问题和答案即使相同也要分成两轮。
        messages = session.snapshot()
        self.assertEqual(messages[:3], before)
        self.assertIsNone(messages[0].turn_id)
        first, second = messages[1].turn_id, messages[3].turn_id
        assert first and second, "两次提问都需要非空的 turn_id"
        self.assertNotEqual(first, second)
        self.assertEqual([m.turn_id for m in messages], [None, first, first, second, second])
        self.assertEqual(session.turn_messages(first), messages[1:3])
        self.assertEqual(session.turn_messages(second), messages[3:])
        self.assertEqual(session.turn_messages("missing"), ())

    def test_invalid_calls_never_run(self):
        for name, args in [("unknown", "{}"), ("add", "{"), ("add", "[]")]:
            with self.subTest(name=name, args=args):
                self.model.decide.return_value = Call("c1", name, args)
                with self.assertRaises(ValueError):
                    run("计算", self.model, self.tools)
        self.tool.assert_not_called()

    def test_duplicate_id_executes_only_once(self):
        self.model.decide.side_effect = [self.call, self.call]
        with self.assertRaisesRegex(RuntimeError, "重复"):
            run("计算", self.model, self.tools)
        self.tool.assert_called_once_with(a=2, b=3)
