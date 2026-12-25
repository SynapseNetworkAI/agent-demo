"""从独立目录执行本项目的离线建库脚本，确认不会污染其他项目的数据库。"""

import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


class InitDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.script = Path(__file__).resolve().parents[1] / "infra/init_db.py"
        self.database = self.root / "独立练习.sqlite3"

    def initialize(self):
        return subprocess.run(
            [sys.executable, str(self.script), "--database", str(self.database)],
            cwd=self.root, capture_output=True, text=True, timeout=10,
        )

    def test_initialize_twice_creates_only_project_tables(self):
        for _ in range(2):
            result = self.initialize()
            self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            tables = {name for name, in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
            )}
        self.assertEqual(tables, {
            "workflow_runs", "workflow_steps", "workflow_agent_turns", "workflow_candidates",
            "workflow_reports", "workflow_approvals", "workflow_operations", "workflow_outbox",
        })

    def test_reject_another_projects_database_before_any_ddl(self):
        # 用一张标记表复现路径填错的情况，不依赖另一个子项目存在。
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE sessions(id INTEGER)")
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("独立数据库", result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("sessions",)])
