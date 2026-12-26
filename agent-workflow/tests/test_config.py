"""仅靠工作流自己的配置即可装配队列和官方执行器。"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_workflow.config import DeepSeekProfile, PermissionMode, load_settings


class WorkflowConfigTests(unittest.TestCase):
    def test_workflow_has_independent_paths(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        config = root / "config/application.toml"
        config.parent.mkdir()
        config.write_text("""
[workflow]
database = "data/queue.db"
workspace_root = "data/checkout"
repositories = ["git@github.com:DemoOrg/Example.git"]
[harness]
default_profile = "official"
[harness.profiles.official]
backend = "deepseek_harness"
model = "offline"
home_root = "data/dsh"
request_timeout_seconds = 60
""", encoding="utf-8")
        # 配置中没有 session 或 model 段，另一个项目的配置文件也可以不存在。
        with patch.dict(os.environ, {
            "AGENT_WORKFLOW_CONFIG": str(config),
            "AGENT_HARNESS_CONFIG": str(root / "missing.toml"),
        }):
            settings = load_settings()
        self.assertEqual(settings.database, root / "data/queue.db")
        profile = settings.profile()
        self.assertIsInstance(profile, DeepSeekProfile)
        self.assertEqual(profile.home_root, root / "data/dsh")
        self.assertEqual(settings.workspace_root, root / "data/checkout")
        self.assertEqual(profile.workspace_root, settings.workspace_root)
        self.assertEqual(settings.repositories, ("git@github.com:DemoOrg/Example.git",))
        self.assertEqual(settings.slugs, ("demoorg/example",))
        self.assertIs(profile.permission_mode, PermissionMode.READ_ONLY)
        self.assertTrue(profile.health_check_enabled)
        self.assertEqual(profile.health_check_interval, 60)
        self.assertFalse((root / "data").exists())

    def test_each_profile_has_independent_permissions_and_health_policy(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "custom.toml"
        path.write_text("""
[workflow]
database = "queue.db"
workspace_root = "work"
[harness]
default_profile = "official"
[harness.profiles.local]
backend = "local"
health_check_interval = 9
[harness.profiles.official]
backend = "deepseek_harness"
model = "test"
home_root = "home"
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
        # 错把外部 SDK 的只读预设写到自研配置时，拒绝启动，避免误以为工具已受限制。
        path = Path(self.enterContext(TemporaryDirectory())) / "local.toml"
        path.write_text("""
[workflow]
database = "queue.db"
workspace_root = "work"
[harness]
default_profile = "local"
[harness.profiles.local]
backend = "local"
permission_mode = "read-only"
""", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "local.permission_mode"):
            load_settings(path)

    def test_invalid_permission_or_health_settings_fail_at_load_time(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "invalid.toml"
        # 使用独立的配置，开发者修改自己的权限和探测间隔后也能重复运行。
        template = """
[workflow]
database = "queue.db"
workspace_root = "work"
[harness]
default_profile = "official"
[harness.profiles.official]
backend = "deepseek_harness"
model = "test"
home_root = "home"
request_timeout_seconds = 60
permission_mode = "read-only"
health_check_enabled = true
health_check_interval = 60
"""
        for original, invalid, field in (
            ('workspace_root = "work"', 'workspace_root = ""', "workflow.workspace_root"),
            ('workspace_root = "work"', 'workspace_root = "."', "workflow.workspace_root"),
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
