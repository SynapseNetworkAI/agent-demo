"""使用项目内的词表离线验证 DeepSeek 分词。"""

from contextlib import chdir

from agent_harness.config import DEFAULT_CONFIG, load_settings
from agent_harness.context.token_meter import create_token_meter
from agent_harness.context.token_meter.deepseek_meter import DeepSeekTokenMeter

from tests.config_fixture import ConfigTestCase


class DeepSeekTokenMeterTests(ConfigTestCase):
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
