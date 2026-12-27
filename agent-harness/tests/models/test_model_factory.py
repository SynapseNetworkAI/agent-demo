"""验证模型适配器的配置传递和上下文协议。"""

from dataclasses import replace
from unittest.mock import patch

from agent_harness.config import load_settings
from agent_harness.context import ContextManager
from agent_harness.context.summary import ContextCompressor, SummaryStrategy
from agent_harness.contracts import Message
from agent_harness.engine import run_from_config
from agent_harness.models.factory import create_model
from agent_harness.models.openai_adapter import OpenAIModel
from agent_harness.session import SessionManager

from tests.config_fixture import ConfigTestCase
from tests.sqlite_fixture import prepare_database


class ModelFactoryTests(ConfigTestCase):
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
