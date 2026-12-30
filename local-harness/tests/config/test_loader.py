"""验证配置路径解析和非法配置的处理。"""

import os
from contextlib import chdir
from unittest.mock import patch

from agent_harness.config import DEFAULT_CONFIG, load_settings
from agent_harness.engine import run_from_config

from tests.config_fixture import ConfigTestCase


class ApplicationConfigTests(ConfigTestCase):
    def test_paths_ignore_working_directory(self):
        self.write_config(database='"relative/test.sqlite3"')
        with chdir(self.root):
            self.assertTrue(DEFAULT_CONFIG.is_file())
            self.assertEqual(load_settings(self.path).session.database,
                             DEFAULT_CONFIG.parents[1] / "relative/test.sqlite3")

    def test_harness_only_reads_its_own_config_directory(self):
        # 整个配置目录移动后，分词器和会话库仍相对于它所属的项目。
        self.write_config(database='"data/chat.db"', tokenizer='tokenizer_path = "config/token.json"')
        config = self.root / "config/application.toml"
        config.parent.mkdir()
        self.path.rename(config)
        with patch.dict(os.environ, {
            "AGENT_HARNESS_CONFIG": str(config),
            "AGENT_WORKFLOW_CONFIG": str(self.root / "missing.toml"),
        }):
            settings = load_settings()
        self.assertEqual(settings.session.database, self.root.resolve() / "data/chat.db")
        self.assertEqual(settings.model.tokenizer_path, self.root.resolve() / "config/token.json")
        self.assertFalse(settings.session.database.exists())

    def test_bad_config_does_not_fall_back(self):
        for case in (dict(provider='"unknown"'), dict(storage='"bad"'), dict(steps=0),
                     dict(steps="true"), dict(save='"false"'), dict(search="true"),
                     dict(timeout="nan")):
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.write_config(**case)
                run_from_config("测试", config_path=self.path)
        self.sdk.assert_not_called()
        self.assertFalse(self.db.exists())
