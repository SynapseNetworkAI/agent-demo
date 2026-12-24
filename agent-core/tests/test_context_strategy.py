"""离线验证统一入口和配置选择。摘要算法仍由手写练习负责。"""

import sqlite3
import unittest
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_core.config import load_settings
from agent_core.context import ContextManager
from agent_core.context.manager import ContextStrategy
from agent_core.context.summary import ContextCompressor, SummaryStrategy
from agent_core.context.window import SlidingWindow
from agent_core.contracts import Answer, Call, Message, Model
from agent_core.engine import run, run_from_config
from agent_core.session import SessionManager
from agent_core.session.summary_store import MemorySummaryStore, SummaryStore

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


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
        self.model.request_tools.return_value = []
        self.model.meter.count_payload.return_value = 0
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
        self.assertEqual(settings.threshold_tokens, 8000)
        self.assertEqual(settings.retain_tokens, 2000)
        self.assertEqual(settings.summary_input_budget, 9808)
        original = self.session.snapshot()
        with patch("agent_core.context.summary.ContextCompressor") as compressor:
            with ContextManager.open(self.model, settings) as manager:
                self.assertEqual(manager.build(self.session), original)
            compressor.assert_not_called()
            self.model.generate_text.assert_not_called()
        direct = ContextManager(self.model.meter, threshold_tokens=2, retain_tokens=1)
        self.assertEqual(direct.build(self.session), original[-1:])
        self.assertEqual(self.session.snapshot(), original)

    def test_only_initialization_accepts_budget_settings(self):
        for cls in (ContextManager, ContextStrategy, SlidingWindow, SummaryStrategy):
            with self.subTest(cls=cls):
                params = signature(cls.build).parameters
                self.assertEqual(list(params), ["self", "session", "memories"])
                self.assertEqual(params["memories"].default, ())
        self.assertNotIn("token_budget", signature(run).parameters)
        with self.assertRaises(ValueError):
            ContextManager(self.model.meter, threshold_tokens=0, retain_tokens=0)

    def test_configured_budget_reaches_window_once(self):
        # 配置影响初始化，循环内的 build 只接收会话与可选记忆。
        self.base = self.base.replace('model = "offline"', 'model = "offline"\ncontext_window = 1000')
        self.configure('[context]\nstrategy = "sliding_window"\nthreshold_ratio = 0.75\n')
        self.model.request_tools.return_value = [{"type": "function"}]
        self.model.meter.count_payload.return_value = 37
        with patch("agent_core.models.factory.create_model", return_value=self.model), \
             patch("agent_core.context.window.SlidingWindow.build", autospec=True,
                   return_value=self.session.snapshot()) as build:
            self.assertEqual(run_from_config("新问题", config_path=self.path), "完成")
        window = build.call_args.args[0]
        self.assertEqual((window.threshold_tokens, window.tool_tokens, window.retain_tokens),
                         (750, 37, 200))
        self.assertEqual(build.call_args.kwargs, {"memories": ()})
        self.model.meter.count_payload.assert_called_once_with([{"type": "function"}])
        self.model.decide.assert_called_once_with(self.session.snapshot())

    def test_summary_uses_same_entry_without_opening_sqlite_in_memory_mode(self):
        self.base = self.base.replace('model = "offline"', 'model = "offline"\ncontext_window = 1000')
        self.model.meter.count_payload.return_value = 23
        self.configure("""
[context]
strategy = "summary"
threshold_ratio = 0.5
retain_ratio = 0.1
summary_cap = 80
""")
        # 临时摘要使用字典，整个任务都不应打开 SQLite 连接。
        with patch("agent_core.models.factory.create_model", return_value=self.model), \
             patch("sqlite3.connect", side_effect=AssertionError("内存模式不应连接数据库")), \
             patch.object(SummaryStrategy, "build", autospec=True,
                          return_value=self.session.snapshot()) as build:
            self.assertEqual(run_from_config("新问题", config_path=self.path), "完成")
        strategy = build.call_args.args[0]
        self.assertIs(strategy.meter, self.model.meter)
        self.assertIsInstance(strategy.compressor, ContextCompressor)
        self.assertIs(strategy.compressor.model, self.model)
        self.assertEqual(strategy.compressor.input_budget, 920)
        self.assertEqual(strategy.compressor.summary_cap, 80)
        self.model.generate_text.assert_not_called()
        self.assertEqual(strategy.summary_cap, 80)
        self.assertEqual(strategy.retain_tokens, 100)
        self.assertEqual((strategy.threshold_tokens, strategy.tool_tokens), (500, 23))
        self.assertEqual(build.call_args.kwargs, {"memories": ()})
        self.assertIsInstance(strategy.store, MemorySummaryStore)
        self.assertFalse(self.db.exists())
        self.model.decide.assert_called_once_with(self.session.snapshot())

    def test_persistent_summary_closes_existing_database(self):
        prepare_database(self.db)
        self.base = self.base.replace('storage = "memory"', 'storage = "sqlite"')
        settings = self.configure('[context]\nstrategy = "summary"\n')
        compressor = ContextCompressor(self.model, input_budget=settings.summary_input_budget,
                                       summary_cap=settings.context.summary_cap)
        with SummaryStrategy.open(compressor, settings, tool_tokens=0) as strategy:
            self.assertIsInstance(strategy.store, SummaryStore)
            self.assertIsNone(strategy.store.load("test"))
        with self.assertRaises(sqlite3.ProgrammingError):
            strategy.store.load("test")

    def test_unavailable_summary_does_not_silently_switch(self):
        settings = self.configure('[context]\nstrategy = "summary"\n')
        self.model.meter = None
        with self.assertRaisesRegex(ValueError, "TokenMeter"):
            with ContextManager.open(self.model, settings):
                self.fail("缺少计量器时不能启用摘要")
        with ContextManager.open(self.model, self.configure()) as manager:
            self.assertEqual(manager.build(self.session), self.session.snapshot())
        self.model.generate_text.assert_not_called()

    def test_tool_loop_reuses_one_model_and_one_compressor(self):
        self.configure('[context]\nstrategy = "summary"\n')
        self.model.decide.side_effect = [Call("c1", "echo", '{"text":"回传"}'), Answer("完成")]

        # 只替换尚未手写的摘要逻辑。用真实会话快照观察两次模型决策收到的输入。
        def snapshot(strategy, session, *, memories):
            return session.snapshot()

        with (
            patch("agent_core.models.factory.create_model", return_value=self.model) as factory,
            patch("agent_core.tools.bootstrap.create_default_registry") as registry,
            patch("agent_core.session.summary_store.MemorySummaryStore") as store,
            patch.object(SummaryStrategy, "build", autospec=True, side_effect=snapshot) as build,
        ):
            registry.return_value.tools.return_value = {"echo": lambda text: text}
            self.assertEqual(run_from_config("测试", config_path=self.path), "完成")

        factory.assert_called_once()
        store.assert_called_once()
        self.model.request_tools.assert_called_once_with()
        self.model.meter.count_payload.assert_called_once_with([])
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
                       'strategy = "summary"\nsummary_cap = 8000', 'stratgey = "summary"',
                       "threshold_ratio = 0", "threshold_ratio = 1.1", "threshold_ratio = nan",
                       "threshold_ratio = true", "retain_ratio = 0.8", "retain_ratio = -0.1",
                       "retain_ratio = inf", "retain_ratio = false", "summary_cap = 1.5"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "context"):
                self.configure("[context]\n" + option)

    def test_large_output_reservation_lowers_threshold_once(self):
        self.base = self.base.replace("max_tokens = 100", "max_tokens = 3500")
        settings = self.configure()
        self.assertEqual(settings.threshold_tokens, 6500)
        self.assertEqual(settings.retain_tokens, 2000)
        self.model.meter.count_payload.return_value = 6500
        with self.assertRaisesRegex(ValueError, "工具定义"):
            with ContextManager.open(self.model, settings):
                self.fail("工具已占满输入预算")

    def test_window_must_leave_space_for_input_and_retention(self):
        for value in ("100", "99", "true", "101"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.path.write_text(self.base.replace(
                    "max_tokens = 100", f"max_tokens = 100\ncontext_window = {value}"
                ), encoding="utf-8")
                load_settings(self.path)

    def test_window_triggers_at_threshold_and_protects_tool_pairs(self):
        # 以每条消息 1 Token 计数。窗口 10，触发阈值 8，近期保留目标 2。
        self.base = self.base.replace("max_tokens = 100", "max_tokens = 2\ncontext_window = 10")
        session = SessionManager.new("window")
        session.append(Message("system", "系统"))
        for tid in ("a", "b", "c"):
            session.append(Message("user", "旧问题", turn_id=tid))
            session.append(Message("assistant", "旧回答", turn_id=tid))
        session.append(Message("user", "查磁盘", turn_id="now"))
        with ContextManager.open(self.model, self.configure()) as manager:
            # 等于阈值时触发。已完成问答保留一轮，其余消息保留系统头与当前轮。
            view = manager.build(session)
            self.assertEqual([m.turn_id for m in view], [None, "c", "c", "now"])
            session.append(Message("assistant", "{}", "c1", "disk", turn_id="now"))
            session.append(Message("tool", "10 GB", "c1", "disk", turn_id="now"))
            self.assertEqual(manager.build(session)[-3:], session.snapshot()[-3:])
            self.assertEqual(session.message_count, 10)
        # 预算在初始化时设好。将工具定义计入后，必要输入本身已经超过阈值。
        small = ContextManager(self.model.meter, threshold_tokens=5, retain_tokens=2, tool_tokens=2)
        with self.assertRaisesRegex(ValueError, "当前轮"):
            small.build(session)

    def test_tool_tokens_count_once_at_boundary_and_after_trimming(self):
        # 3 条消息 + 2 个工具 Token 刚好达到 5。留给旧问答的空间只有 1。
        original = self.session.snapshot()
        below = ContextManager(self.model.meter, threshold_tokens=6, retain_tokens=1, tool_tokens=2)
        self.assertEqual(below.build(self.session), original)
        at = ContextManager(self.model.meter, threshold_tokens=5, retain_tokens=1, tool_tokens=2)
        self.assertEqual(at.build(self.session), original[-1:])
        # 仅剩必要消息时，最终输入恰好等于阈值也允许发送。
        tight = ContextManager(self.model.meter, threshold_tokens=3, retain_tokens=1, tool_tokens=2)
        self.assertEqual(tight.build(self.session), original[-1:])
        self.assertEqual(self.session.snapshot(), original)

    def test_summary_cap_is_fixed_when_threshold_changes(self):
        for ratio in (0.6, 0.8):
            settings = self.configure(f'[context]\nstrategy = "summary"\nthreshold_ratio = {ratio}\n')
            with patch.object(SummaryStrategy, "build", autospec=True,
                              return_value=self.session.snapshot()) as build, \
                 ContextManager.open(self.model, settings) as manager:
                manager.build(self.session, memories=("用户偏好中文",))
                strategy = build.call_args.args[0]
                self.assertEqual(strategy.threshold_tokens, int(10000 * ratio))
                self.assertEqual(strategy.summary_cap, 192)
                self.assertEqual(strategy.compressor.input_budget, 9808)
                self.assertEqual(build.call_args.kwargs, {"memories": ("用户偏好中文",)})

    def test_below_threshold_does_not_apply_retention_target(self):
        with ContextManager.open(self.model, self.configure("[context]\nretain_ratio = 0")) as manager:
            self.assertEqual(manager.build(self.session), self.session.snapshot())
