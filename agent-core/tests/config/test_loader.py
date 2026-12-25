"""验证配置路径解析和非法配置的处理。"""

from contextlib import chdir

from agent_core.config import DEFAULT_CONFIG, load_settings
from agent_core.engine import run_from_config

from tests.config_fixture import ConfigTestCase


class ApplicationConfigTests(ConfigTestCase):
    def test_paths_ignore_working_directory(self):
        self.write_config(database='"relative/test.sqlite3"')
        with chdir(self.root):
            self.assertTrue(DEFAULT_CONFIG.is_file())
            self.assertEqual(load_settings(self.path).session.database,
                             DEFAULT_CONFIG.parents[1] / "relative/test.sqlite3")

    def test_bad_config_does_not_fall_back(self):
        for case in (dict(provider='"unknown"'), dict(storage='"bad"'), dict(steps=0),
                     dict(steps="true"), dict(save='"false"'), dict(search="true"),
                     dict(timeout="nan")):
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.write_config(**case)
                run_from_config("测试", config_path=self.path)
        self.sdk.assert_not_called()
        self.assertFalse(self.db.exists())
