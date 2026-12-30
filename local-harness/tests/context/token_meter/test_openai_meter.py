"""验证 OpenAI 计量器的延迟加载和未知模型报错。"""

from unittest.mock import patch

from agent_harness.config import load_settings
from agent_harness.context.token_meter import create_token_meter
from agent_harness.context.token_meter.openai_meter import OpenAITokenMeter
from agent_harness.contracts import Message
from agent_harness.models.factory import create_model
from agent_harness.models.openai_adapter import OpenAIModel

from tests.config_fixture import ConfigTestCase


class OpenAITokenMeterTests(ConfigTestCase):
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
