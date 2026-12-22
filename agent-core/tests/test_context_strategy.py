"""离线验证统一入口和配置选择。摘要算法仍由手写练习负责。"""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_core.config import load_settings
from agent_core.context import ContextManager
from agent_core.context.summary import ContextCompressor, SummaryStrategy
from agent_core.contracts import Answer, Call, Message, Model
from agent_core.engine import run_from_config
from agent_core.session import SessionManager


class ContextStrategyTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "application.toml"
        self.db = root / "test.sqlite3"
        self.base = f"""
[agent]
max_steps = 2
timeout = 10
max_parallel_tools = 1
[model]
provider = "deepseek"
timeout = 5
max_retries = 0
[model.deepseek]
model = "offline"
base_url = "https://test.invalid"
api_key_env = "TEST_API_KEY"
max_tokens = 100
temperature = 0
thinking = false
web_search = false
[session]
storage = "memory"
database = "{self.db.as_posix()}"
auto_save = true
"""
        # 只提供 Model 协议中的能力。若上层尝试访问 SDK 客户端，测试会直接失败。
        self.model = Mock(spec=Model)
        self.model.meter = Mock()
        self.model.meter.count.side_effect = len
        self.model.decide.return_value = Answer("完成")
        self.session = SessionManager.new("test")
        self.session.append(Message("user", "旧问题", turn_id="t1"))
        self.session.append(Message("assistant", "旧回答", turn_id="t1"))
        self.session.append(Message("user", "新问题", turn_id="t2"))

    def configure(self, options=""):
        self.path.write_text(self.base + options, encoding="utf-8")
        return load_settings(self.path)

    def test_existing_config_and_direct_constructor_use_window(self):
        settings = self.configure()
        self.assertEqual(settings.context.strategy, "sliding_window")
        self.assertEqual(settings.context.token_budget, 1024)
        original = self.session.snapshot()
        with patch("agent_core.context.summary.ContextCompressor") as compressor:
            with ContextManager.open(self.model, settings) as manager:
                self.assertEqual(manager.build(self.session, token_budget=3), original)
                self.assertEqual(manager.build(self.session, token_budget=2), original[-1:])
            compressor.assert_not_called()
            self.model.generate_text.assert_not_called()
        direct = ContextManager(self.model.meter)
        self.assertEqual(direct.build(self.session, token_budget=2), original[-1:])
        self.assertEqual(self.session.snapshot(), original)

    def test_configured_budget_reaches_each_build(self):
        self.configure('[context]\nstrategy = "sliding_window"\ntoken_budget = 37\n')
        with patch("agent_core.models.factory.create_model", return_value=self.model), \
             patch("agent_core.context.window.SlidingWindow.build",
                   return_value=self.session.snapshot()) as build:
            self.assertEqual(run_from_config("新问题", config_path=self.path), "完成")
        self.assertEqual(build.call_args.kwargs["token_budget"], 37)
        self.model.decide.assert_called_once_with(self.session.snapshot())

    def test_summary_uses_same_entry_and_closes_storage(self):
        self.configure("""
[context]
strategy = "summary"
token_budget = 500
summary_cap = 80
summary_input_budget = 900
""")
        # 只替换尚待手写的存储和摘要处理。配置解析、策略选择及资源释放走真实路径。
        with patch("agent_core.models.factory.create_model", return_value=self.model), \
             patch("agent_core.session.summary_store.SummaryStore") as store, \
             patch.object(SummaryStrategy, "build", autospec=True,
                          return_value=self.session.snapshot()) as build:
            self.assertEqual(run_from_config("新问题", config_path=self.path), "完成")
        strategy = build.call_args.args[0]
        self.assertIs(strategy.meter, self.model.meter)
        self.assertIsInstance(strategy.compressor, ContextCompressor)
        self.assertIs(strategy.compressor.model, self.model)
        self.assertEqual(strategy.compressor.input_budget, 900)
        self.model.generate_text.assert_not_called()
        self.assertEqual(strategy.summary_cap, 80)
        self.assertEqual(build.call_args.kwargs["token_budget"], 500)
        self.assertFalse(store.call_args.kwargs["check_saved"])
        self.assertFalse(self.db.exists())
        with self.assertRaises(sqlite3.ProgrammingError):
            store.call_args.args[0].execute("SELECT 1")
        self.model.decide.assert_called_once_with(self.session.snapshot())

    def test_unavailable_summary_does_not_silently_switch(self):
        settings = self.configure('[context]\nstrategy = "summary"\n')
        self.model.meter = None
        with self.assertRaisesRegex(ValueError, "TokenMeter"):
            with ContextManager.open(self.model, settings):
                self.fail("缺少计量器时不能启用摘要")
        with ContextManager.open(self.model, self.configure()) as manager:
            self.assertEqual(manager.build(self.session, token_budget=1), self.session.snapshot())
        self.model.generate_text.assert_not_called()

    def test_tool_loop_reuses_one_model_and_one_compressor(self):
        self.configure('[context]\nstrategy = "summary"\n')
        self.model.decide.side_effect = [Call("c1", "echo", '{"text":"回传"}'), Answer("完成")]

        # 只替换尚未手写的摘要逻辑。用真实会话快照观察两次模型决策收到的输入。
        def snapshot(strategy, session, *, token_budget, memories):
            return session.snapshot()

        with (
            patch("agent_core.models.factory.create_model", return_value=self.model) as factory,
            patch("agent_core.tools.bootstrap.create_default_registry") as registry,
            patch("agent_core.session.summary_store.SummaryStore") as store,
            patch.object(SummaryStrategy, "build", autospec=True, side_effect=snapshot) as build,
        ):
            registry.return_value.tools.return_value = {"echo": lambda text: text}
            self.assertEqual(run_from_config("测试", config_path=self.path), "完成")

        factory.assert_called_once()
        store.assert_called_once()
        self.assertEqual(build.call_count, 2)
        first_strategy, second_strategy = (call.args[0] for call in build.call_args_list)
        self.assertIs(first_strategy.compressor, second_strategy.compressor)
        self.assertIs(first_strategy.compressor.model, self.model)
        first, second = (call.args[0] for call in self.model.decide.call_args_list)
        self.assertEqual([m.role for m in first], ["user"])
        self.assertEqual([m.role for m in second], ["user", "assistant", "tool"])
        self.assertEqual(second[0], first[0])
        self.assertEqual(second[1].call_id, second[2].call_id)
        self.assertEqual(second[2].text, "回传")

    def test_invalid_settings_fail_before_model_creation(self):
        for option in ('strategy = "other"', "token_budget = true", "token_budget = 0",
                       "summary_input_budget = -1", "summary_cap = 0",
                       'strategy = "summary"\nsummary_cap = 1024', 'stratgey = "summary"'):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "context"):
                self.configure("[context]\n" + option)
