"""自研执行器集成测试使用独立数据库，复用真实配置，不复制整个配置模板。"""

import os
import sqlite3
from contextlib import closing
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_harness.config import DEFAULT_CONFIG
from agent_harness.tools.bootstrap import create_default_registry


def prepare_session_database(path: Path) -> None:
    """仅自研 SDK 联调用此夹具。任务库和会话库使用各自的 SQL 与文件。"""
    from agent_harness.config.loader import PROJECT_ROOT

    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript((PROJECT_ROOT / "sql/schema.sql").read_text(encoding="utf-8"))


class ConfigTestCase(unittest.TestCase):
    """只为 executor_lab 装配自研 SDK。普通 Workflow 请求不会导入这些依赖。"""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "data" / "test.sqlite3"
        self.path = DEFAULT_CONFIG
        self.registry = create_default_registry()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.sdk = self.enterContext(patch("agent_harness.models.deepseek.OpenAI"))
