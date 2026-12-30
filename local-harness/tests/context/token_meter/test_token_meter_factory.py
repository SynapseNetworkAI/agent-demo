"""验证创建计量器时显式配置和默认配置的选择。"""

from dataclasses import replace
from unittest.mock import patch

from agent_harness.config import load_settings
from agent_harness.context.token_meter import create_token_meter
from agent_harness.context.token_meter.openai_meter import OpenAITokenMeter

from tests.config_fixture import ConfigTestCase


class TokenMeterFactoryTests(ConfigTestCase):
    @patch("agent_harness.context.token_meter.factory.get_settings")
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
