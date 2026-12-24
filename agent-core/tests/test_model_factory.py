"""用临时配置和模拟客户端验证模块间的数据传递。"""

import os
import unittest
from contextlib import chdir
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_core.config import DEFAULT_CONFIG, load_settings
from agent_core.context import ContextManager
from agent_core.context.summary import ContextCompressor, SummaryStrategy
from agent_core.context.token_meter import create_token_meter
from agent_core.context.token_meter.deepseek_meter import DeepSeekTokenMeter
from agent_core.context.token_meter.openai_meter import OpenAITokenMeter
from agent_core.contracts import Answer, Message
from agent_core.engine import run_from_config
from agent_core.models.factory import create_model
from agent_core.models.openai_adapter import OpenAIModel
from agent_core.session import SessionManager
from agent_core.session.sqllite import SQLiteSessionStore
from agent_core.tools.bootstrap import create_default_registry

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


class ApplicationConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "application.toml"
        self.db = self.root / "data" / "test.sqlite3"
        self.registry = create_default_registry()
        self.enterContext(patch.dict(os.environ, {"TEST_MODEL_KEY": "offline"}, clear=True))
        self.sdk = self.enterContext(patch("agent_core.models.deepseek.OpenAI"))
        self.write_config()

    def write_config(self, **overrides):
        # 测试数据库使用临时绝对路径，避免读写真正的会话。
        values = dict(provider='"deepseek"', steps=2, storage='"sqlite"', save="true",
                      timeout=10, search="false", database=f'"{self.db.as_posix()}"',
                      tokenizer="")
        values.update(overrides)
        self.path.write_text("""
[agent]
max_steps = {steps}
timeout = {timeout}
max_parallel_tools = 1
[model]
provider = {provider}
timeout = 7
max_retries = 0
[model.deepseek]
model = "test-model"
base_url = "https://test.invalid"
max_tokens = 128
temperature = 0.4
api_key_env = "TEST_MODEL_KEY"
thinking = false
web_search = {search}
{tokenizer}
[model.openai]
model = "example"
base_url = "https://openai.invalid"
api_key_env = "OPENAI_API_KEY"
max_tokens = 256
temperature = 0
[session]
storage = {storage}
database = {database}
auto_save = {save}
""".format(**values), encoding="utf-8")

    def test_paths_ignore_working_directory(self):
        self.write_config(database='"relative/test.sqlite3"')
        with chdir(self.root):
            self.assertTrue(DEFAULT_CONFIG.is_file())
            self.assertEqual(load_settings(self.path).session.database,
                             DEFAULT_CONFIG.parents[1] / "relative/test.sqlite3")

    def test_local_deepseek_tokenizer(self):
        # 旧配置不依赖分词器。指定路径后，切换工作目录也能离线分词。
        self.assertIsNone(load_settings(self.path).model.tokenizer_path)
        self.write_config(tokenizer='tokenizer_path = "config/tokenizers/deepseek/tokenizer.json"')
        with chdir(self.root):
            config = load_settings(self.path).model
            self.assertEqual(config.tokenizer_path, DEFAULT_CONFIG.parent / "tokenizers/deepseek/tokenizer.json")
            meter = create_token_meter(config)
            self.assertIsInstance(meter, DeepSeekTokenMeter)
            self.assertEqual(meter.text_tokens("磁盘还剩多少"), 3)
            self.assertEqual(meter.text_tokens("我的电脑磁盘剩余空间是多少？"), 7)
            self.assertEqual(meter.text_tokens(""), 0)
            self.assertEqual(meter.count(()), 0)
            self.assertEqual(meter.count_payload([]), 0)
        self.sdk.assert_not_called()

    @patch("agent_core.context.token_meter.factory.get_settings")
    def test_meter_does_not_mix_explicit_and_default_configs(self, defaults):
        config = load_settings(self.path).model
        with self.assertRaisesRegex(ValueError, "tokenizer_path"):
            create_token_meter(config)
        with self.assertRaisesRegex(ValueError, "unknown"):
            create_token_meter(replace(config, provider="unknown"))
        defaults.assert_not_called()

        # 省略参数时才读取缓存的默认配置。
        self.write_config(provider='"openai"')
        defaults.return_value = load_settings(self.path)
        self.assertIsInstance(create_token_meter(), OpenAITokenMeter)
        defaults.assert_called_once_with()

    @patch("tiktoken.encoding_for_model")
    def test_openai_meter_loads_encoding_once(self, encoding):
        # 模拟词表，避免首次加载 tiktoken 时联网下载。
        self.write_config(provider='"openai"')
        model = create_model(self.registry, load_settings(self.path).model)
        assert isinstance(model, OpenAIModel)
        self.assertIsInstance(model.meter, OpenAITokenMeter)
        self.assertEqual(model.meter.text_tokens(""), 0)
        self.assertEqual(model.meter.count(()), 0)
        encoding.assert_not_called()
        encoding.return_value.encode_ordinary.return_value = [10, 20]
        self.assertEqual(model.meter.text_tokens("你好"), 2)
        self.assertEqual(model.meter.count((Message("user", "你好"),)), 2)
        encoding.return_value.encode_ordinary.assert_called_with('[{"role":"user","content":"你好"}]')
        self.assertEqual(model.meter.count_payload([{"role": "user", "content": "你好"}]), 2)
        encoding.assert_called_once_with("example")
        encoding.return_value.encode_ordinary.assert_called_with('[{"role":"user","content":"你好"}]')
        self.sdk.assert_not_called()

    @patch("tiktoken.encoding_for_model", side_effect=KeyError)
    def test_unknown_openai_model_reports_its_name(self, _encoding):
        self.write_config(provider='"openai"')
        meter = create_token_meter(load_settings(self.path).model)
        with self.assertRaisesRegex(ValueError, "example"):
            meter.text_tokens("你好")

    @patch("tiktoken.encoding_for_model")
    def test_openai_counts_context_before_calling_decide_stub(self, encoding):
        prepare_database(self.db)
        # 即使模型请求还未实现，进入 decide 前也应该按同一套流程检查预算。
        encoding.return_value.encode_ordinary.return_value = [1, 2]
        self.write_config(provider='"openai"')
        model = create_model(self.registry, load_settings(self.path).model)
        assert isinstance(model, OpenAIModel)
        self.assertEqual(model.model_name, "example")
        self.assertIs(model.registry, self.registry)
        with self.assertRaisesRegex(NotImplementedError, "OpenAIModel.decide"):
            run_from_config("测试", config_path=self.path)
        encoding.assert_called_once_with("example")
        self.sdk.assert_not_called()

    @patch("tiktoken.encoding_for_model")
    def test_providers_share_one_compressor_class_and_reuse_their_own_meter(self, encoding):
        encoding.return_value.encode_ordinary.return_value = [1, 2]
        session = SessionManager.new("test")
        session.append(Message("user", "旧问题", turn_id="t1"))
        session.append(Message("assistant", "旧回答", turn_id="t1"))
        session.append(Message("user", "新问题", turn_id="t2"))
        original = session.snapshot()
        for provider in ("deepseek", "openai"):
            with self.subTest(provider=provider):
                self.write_config(provider=f'"{provider}"', storage='"memory"',
                                  tokenizer='tokenizer_path = "config/tokenizers/deepseek/tokenizer.json"')
                settings = load_settings(self.path)
                model = create_model(self.registry, settings.model)
                # 模拟三条消息占 9000 Token，触发两个模型共用的滑动窗口。
                with patch.object(model.meter, "count", side_effect=lambda h: len(h) * 3000), \
                     ContextManager.open(model, settings) as manager:
                    self.assertEqual(manager.build(session), original[-1:])

                # 切换策略后继续使用同一模型。只模拟留给用户手写的 build。
                settings = replace(settings, context=replace(settings.context, strategy="summary"))
                with patch.object(SummaryStrategy, "build", autospec=True, return_value=original) as build, \
                     ContextManager.open(model, settings) as manager:
                    self.assertEqual(manager.build(session), original)
                strategy = build.call_args.args[0]
                self.assertIs(strategy.meter, model.meter)
                self.assertIs(type(strategy.compressor), ContextCompressor)
                self.assertIs(strategy.compressor.model, model)
                self.assertIs(strategy.compressor.meter, model.meter)
                self.assertEqual(strategy.compressor.input_budget, settings.summary_input_budget)
                self.assertEqual(strategy.store.policy, f"{provider}:{settings.model.model}:summary-v1")
                # 两个供应商只需提供相同的纯文本接口，摘要器无需识别 SDK。
                with patch.object(model.meter, "count", return_value=700), \
                     patch.object(model, "generate_text", return_value="旧摘要") as generate:
                    result = strategy.compressor.summarize(original[:2], max_tokens=80)
                self.assertEqual(result, Message("user", "旧摘要"))
                generate.assert_called_once()
                self.assertEqual(generate.call_args.kwargs["max_tokens"], 80)
        self.sdk.assert_called_once()
        self.sdk.return_value.chat.completions.create.assert_not_called()
        self.assertEqual(session.snapshot(), original)

    def test_deepseek_settings_reach_request(self):
        prepare_database(self.db)
        create = self.sdk.return_value.chat.completions.create
        create.return_value.usage = None
        choice = create.return_value.choices[0]
        choice.finish_reason = "stop"
        choice.message.content = "测试成功"
        choice.message.model_dump_json.return_value = '{"role":"assistant","content":"测试成功"}'
        self.assertEqual(run_from_config("测试", config_path=self.path), "测试成功")
        self.sdk.assert_called_once_with(api_key="offline", base_url="https://test.invalid",
                                         timeout=7, max_retries=0)
        request = create.call_args.kwargs
        self.assertEqual(request["model"], "test-model")
        self.assertEqual(request["temperature"], 0.4)
        self.assertEqual(request["max_tokens"], 128)
        self.assertEqual(request["extra_body"]["thinking"]["type"], "disabled")
        self.assertEqual(request["extra_body"]["tools"], list(self.registry.schemas()))

    def test_bad_config_does_not_fall_back(self):
        for case in (dict(provider='"unknown"'), dict(storage='"bad"'), dict(steps=0),
                     dict(steps="true"), dict(save='"false"'), dict(search="true"),
                     dict(timeout="nan")):
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.write_config(**case)
                run_from_config("测试", config_path=self.path)
        self.sdk.assert_not_called()
        self.assertFalse(self.db.exists())

    @patch("agent_core.models.factory.create_model")
    def test_resume_and_disable_save(self, factory):
        prepare_database(self.db)
        factory.return_value.meter = None
        decide = factory.return_value.decide
        decide.return_value = Answer("你好", raw_message='{"role":"assistant","content":"你好"}')
        run_from_config("第一问", config_path=self.path, session_id="abc")
        self.write_config(save="false")
        run_from_config("第二问", config_path=self.path, session_id="abc")
        history = decide.call_args.args[0]
        self.assertEqual([m.text for m in history], ["第一问", "你好", "第二问"])
        self.assertEqual(history[1].raw_message, decide.return_value.raw_message)
        with SQLiteSessionStore(self.db) as store:
            saved = store.load("abc")
            assert saved is not None
            self.assertEqual(saved.snapshot(), history[:2])

    @patch("agent_core.models.factory.create_model")
    def test_memory_and_disabled_save_do_not_create_files(self, factory):
        factory.return_value.meter = None
        factory.return_value.decide.return_value = Answer("完成")
        for case in (dict(storage='"memory"'), dict(save="false")):
            self.write_config(**case)
            run_from_config("测试", config_path=self.path, session_id="abc")
            self.assertFalse(self.db.exists())

    @patch("agent_core.engine.uuid4", side_effect=["t1", "t2"])
    @patch("agent_core.models.factory.create_model")
    def test_failed_turn_keeps_previous_snapshot(self, factory, new_id):
        prepare_database(self.db)
        factory.return_value.meter = None
        factory.return_value.decide.side_effect = [Answer("成功"), RuntimeError("失败")]
        run_from_config("第一问", config_path=self.path, session_id="abc")
        with self.assertRaisesRegex(RuntimeError, "失败"):
            run_from_config("第二问", config_path=self.path, session_id="abc")
        self.assertEqual(new_id.call_count, 2)
        with SQLiteSessionStore(self.db) as store:
            saved = store.load("abc")
            assert saved is not None
            self.assertEqual(saved.snapshot(), (
                Message("user", "第一问", turn_id="t1"),
                Message("assistant", "成功", turn_id="t1"),
            ))
            self.assertEqual(saved.turn_messages("t2"), ())

    @patch("agent_core.models.factory.create_model")
    def test_engine_limits(self, factory):
        prepare_database(self.db)
        from agent_core.contracts import Call
        factory.return_value.meter = None
        self.write_config(steps=1)
        factory.return_value.decide.return_value = Call("c1", "get_disk_space", "{}")
        with self.assertRaisesRegex(RuntimeError, "最大模型决策次数"):
            run_from_config("测试", config_path=self.path)
        with patch("agent_core.engine.monotonic", side_effect=[0, 1, 11]):
            with self.assertRaises(TimeoutError):
                run_from_config("测试", config_path=self.path)
