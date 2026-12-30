"""仅靠工作流自己的配置即可装配队列和官方执行器。"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_workflow.config import DeepSeekProfile, PermissionMode, load_settings
from agent_harness_sdk.metering import CostCalculator
from agent_workflow.workflow.domain.errors import ConfigurationError
from tests.metering.fixtures import CALL, PRICE


class WorkflowConfigTests(unittest.TestCase):
    def test_metering_prices_are_optional_and_checked_when_loading(self):
        """价格表可以留空，提供有效规则后能够计价，错误的规则在配置加载阶段被拒绝。"""
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "application.toml"
        base = """
[workflow]
data_root = "data"
[harness]
default_profile = "local"
[harness.profiles.local]
backend = "local"
"""
        rule = """
[[metering.prices]]
version = "demo-1"
provider = "demo"
model = "flash"
currency = "CNY"
valid_from = "1970-01-01 08:00:01"
valid_until = "1970-01-01 08:00:05"
input_per_million = "1"
cache_read_per_million = 0.02
cache_write_per_million = 1
output_per_million = "4"
"""
        path.write_text(base)
        self.assertIsNone(CostCalculator(catalog=load_settings(path).price_catalog).quote(CALL))
        path.write_text(base + rule)
        self.assertEqual(CostCalculator(catalog=load_settings(path).price_catalog).quote(CALL), PRICE)
        for invalid in (rule + rule, rule.replace("0.02", "-1"), rule.replace("08:00:05", "08:00:00")):
            path.write_text(base + invalid)
            with self.assertRaises(ConfigurationError):
                load_settings(path)

    def test_workflow_has_independent_paths(self):
        """工作流库、SDK 会话和工作区都由统一数据根派生，读取配置时不在磁盘上创建目录。"""
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        config = root / "config/application.toml"
        config.parent.mkdir()
        config.write_text("""
[workflow]
data_root = "data"
repositories = ["git@github.com:DemoOrg/Example.git"]
[harness]
default_profile = "official"
[harness.profiles.official]
backend = "deepseek_harness"
model = "offline"
request_timeout_seconds = 60
""", encoding="utf-8")
        # 配置中没有 session 或 model 段，另一个项目的配置文件也可以不存在。
        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_CONFIG": str(config),
            "AGENT_HARNESS_CONFIG": str(root / "missing.toml"),
        }):
            settings = load_settings()
        self.assertEqual(settings.data_root, root / "data")
        self.assertEqual(settings.database, root / "data/workflow.sqlite3")
        profile = settings.profile()
        self.assertIsInstance(profile, DeepSeekProfile)
        self.assertEqual(profile.home_root, root / "data/dsh")
        self.assertEqual(settings.workspace_root, root / "data/workspace")
        self.assertEqual(profile.workspace_root, settings.workspace_root)
        self.assertEqual(settings.repositories, ("git@github.com:DemoOrg/Example.git",))
        self.assertEqual(settings.slugs, ("demoorg/example",))
        self.assertIs(profile.permission_mode, PermissionMode.READ_ONLY)
        self.assertTrue(profile.health_check_enabled)
        self.assertEqual(profile.health_check_interval, 60)
        self.assertFalse((root / "data").exists())

    def test_tilde_is_expanded_once_for_all_consumers_without_creating_directories(self):
        """以波浪号开头的路径只展开一次，各模块解析到同一数据根，加载阶段保持只读。"""
        # 只借用项目的配置格式。临时 HOME 中不应因为 import 或读取配置就出现空库。
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        path = home / "custom.toml"
        path.write_text("""
[workflow]
data_root = "~/.agent_workflow/data"
[harness]
default_profile = "ds"
[harness.profiles.ds]
backend = "deepseek_harness"
model = "offline"
request_timeout_seconds = 10
""", encoding="utf-8")
        with patch.dict(os.environ, {"HOME": str(home)}):
            settings = load_settings(path)
        base = home / ".agent_workflow/data"
        self.assertEqual(settings.data_root, base)
        self.assertEqual(settings.database, base / "workflow.sqlite3")
        self.assertEqual(settings.workspace_root, base / "workspace")
        self.assertEqual(settings.profile().workspace_root, settings.workspace_root)
        self.assertEqual(settings.profile().home_root, base / "dsh")
        self.assertFalse(base.exists())

    def test_old_paths_cannot_silently_select_another_database_or_archive(self):
        """遇到旧版分散路径配置时明确要求统一数据根，避免静默切换到其他数据库或归档。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "custom.toml"
        for workflow, profile in [('database = "old.db"', ''), ('workspace_root = "old"', ''),
                                  ('', 'home_root = "old"')]:
            with self.subTest(workflow=workflow, profile=profile):
                path.write_text(f"""
[workflow]
data_root = "new"
{workflow}
[harness]
default_profile = "ds"
[harness.profiles.ds]
backend = "deepseek_harness"
model = "offline"
request_timeout_seconds = 10
{profile}
""", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "data_root"):
                    load_settings(path)

    def test_storage_cannot_redirect_to_another_subdirectory(self):
        """存储子目录若通过符号链接指向其他位置，配置加载应拒绝该路径。"""
        # 启动前拒绝重叠路径。不能让可写的工作树通过符号链接指向历史会话。
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (root / "data").mkdir()
        (root / "data/workspace").symlink_to(root / "data/dsh", target_is_directory=True)
        config = root / "custom.toml"
        config.write_text("""
[workflow]
data_root = "data"
[harness]
default_profile = "local"
[harness.profiles.local]
backend = "local"
""", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "符号链接"):
            load_settings(config)

    def test_each_profile_has_independent_permissions_and_health_policy(self):
        """不同执行配置可以独立设置权限、健康检查间隔和开关，切换时不能互相覆盖。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "custom.toml"
        path.write_text("""
[workflow]
data_root = "data"
[harness]
default_profile = "official"
[harness.profiles.local]
backend = "local"
health_check_interval = 9
[harness.profiles.official]
backend = "deepseek_harness"
model = "test"
request_timeout_seconds = 60
permission_mode = "workspace-write"
health_check_enabled = false
health_check_interval = 20
""", encoding="utf-8")
        settings = load_settings(path)
        self.assertIs(settings.profile().permission_mode, PermissionMode.WORKSPACE_WRITE)
        self.assertEqual(settings.profile().health_check_interval, 20)
        self.assertFalse(settings.profile().health_check_enabled)
        self.assertTrue(settings.profile("local").health_check_enabled)
        self.assertEqual(settings.profile("local").health_check_interval, 9)

    def test_local_tools_cannot_be_restricted_by_an_official_sdk_preset(self):
        """自研执行器不能误用官方 SDK 专属权限配置，避免造成工具权限已受限的错觉。"""
        # 错把外部 SDK 的只读预设写到自研配置时，拒绝启动，避免误以为工具已受限制。
        path = Path(self.enterContext(TemporaryDirectory())) / "local.toml"
        path.write_text("""
[workflow]
data_root = "data"
[harness]
default_profile = "local"
[harness.profiles.local]
backend = "local"
permission_mode = "read-only"
""", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "local.permission_mode"):
            load_settings(path)

    def test_invalid_permission_or_health_settings_fail_at_load_time(self):
        """非法权限模式或健康检查参数必须在启动前指出具体配置字段。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "invalid.toml"
        # 使用独立的配置，开发者修改自己的权限和探测间隔后也能重复运行。
        template = """
[workflow]
data_root = "data"
[harness]
default_profile = "official"
[harness.profiles.official]
backend = "deepseek_harness"
model = "test"
request_timeout_seconds = 60
permission_mode = "read-only"
health_check_enabled = true
health_check_interval = 60
"""
        for original, invalid, field in (
            ('data_root = "data"', 'data_root = ""', "workflow.data_root"),
            ('data_root = "data"', 'data_root = "."', "workflow.data_root"),
            ('"read-only"', '"danger-full-access"', "permission_mode"),
            ('"read-only"', '"typo"', "permission_mode"),
            ("health_check_enabled = true", 'health_check_enabled = "false"', "health_check_enabled"),
            ("health_check_interval = 60", "health_check_interval = 0", "health_check_interval"),
            ("health_check_interval = 60", "health_check_interval = true", "health_check_interval"),
        ):
            with self.subTest(invalid=invalid):
                path.write_text(template.replace(original, invalid), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, field):
                    load_settings(path)
