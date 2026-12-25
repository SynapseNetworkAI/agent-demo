"""仅靠工作流自己的配置即可装配队列和官方执行器。"""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_workflow.config import DeepSeekProfile, load_settings


class WorkflowConfigTests(unittest.TestCase):
    def test_workflow_has_independent_paths(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        config = root / "config/application.toml"
        config.parent.mkdir()
        config.write_text("""
[workflow]
database = "data/queue.db"
[harness]
default_profile = "official"
[harness.profiles.official]
backend = "deepseek_harness"
model = "offline"
home_root = "data/dsh"
workspace_root = "data/workspaces"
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
        self.assertEqual(profile.workspace_root, root / "data/workspaces")
        self.assertFalse((root / "data").exists())
