"""共用临时配置、独立数据库路径和模拟客户端，每个测试用例重新初始化。"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_harness.tools.bootstrap import create_default_registry


class ConfigTestCase(unittest.TestCase):
    """只提供配置和测试环境，具体用例放在各模块的 test_*.py 中。"""

    def setUp(self):
        # enterContext 会在每个用例结束时恢复环境变量、撤销模拟并清理临时目录。
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "application.toml"
        self.db = self.root / "data" / "test.sqlite3"
        self.registry = create_default_registry()
        self.enterContext(patch.dict(os.environ, {"TEST_MODEL_KEY": "offline"}, clear=True))
        self.sdk = self.enterContext(patch("agent_harness.models.deepseek.OpenAI"))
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
