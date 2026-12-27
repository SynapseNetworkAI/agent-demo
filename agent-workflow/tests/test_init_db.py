"""从独立目录执行本项目的离线建库脚本，确认不会污染其他项目的数据库。"""

import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from tests.workflow.test_workflow_lease import submit_task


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

    def test_init_api_and_worker_share_the_configured_root(self):
        """离线建库与 API、Worker 使用相同的配置路径，只初始化数据库，不创建运行时工作目录。"""
        # 从项目外的 cwd 执行，确认三个进程都读同一份配置，且不会把相对路径拼到 cwd 下。
        config = self.root / "部署/config/application.toml"
        config.parent.mkdir(parents=True)
        config.write_text("""
[workflow]
data_root = "本地 数据"
[harness]
default_profile = "local"
[harness.profiles.local]
backend = "local"
""", encoding="utf-8")
        database = config.parents[1].resolve() / "本地 数据/workflow.sqlite3"
        env = {**os.environ, "AGENT_WORKFLOW_CONFIG": str(config),
               "PYTHONPATH": str(self.script.parents[1] / "src")}
        for args in ([str(self.script)],
                     ["-c", "from agent_workflow.api.main import database_path; print(database_path())"],
                     ["-m", "agent_workflow.workflow.worker", "--check-db"]):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-B", *args], cwd=self.root, env=env,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(str(database), result.stdout)
        self.assertTrue(database.is_file())
        self.assertFalse((self.root / "本地 数据").exists())
        self.assertFalse((database.parent / "dsh").exists())
        self.assertFalse((database.parent / "workspace").exists())

    def test_column_descriptions_match_every_business_column(self):
        """数据库字段说明必须覆盖每个业务列，并为每个字段提供中文解释。"""
        # 仅在临时库中对照真实字段。新增列时若漏写、重写或写错序号，测试就会失败。
        result = self.initialize()
        self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            expected = db.execute("""
                SELECT t.name, c.cid + 1, c.name
                FROM sqlite_master AS t JOIN pragma_table_info(t.name) AS c
                WHERE t.type = 'table' AND t.name NOT GLOB 'sqlite_*'
            """).fetchall()
            rows = db.execute("""
                SELECT table_name, ordinal_position, column_name, description
                FROM column_descriptions
            """).fetchall()
        self.assertCountEqual([row[:3] for row in rows], expected)
        for table, _, column, description in rows:
            self.assertRegex(description, r"[一-鿿]", f"{table}.{column} 缺少中文说明")

    def test_initialize_twice_creates_only_project_tables(self):
        """重复执行初始化只产生本项目规定的表，不复制表或引入其他模块的存储。"""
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
            "workflow_model_calls",
        })

    def test_reinitializing_preserves_current_tasks_without_creating_backups(self):
        """已有任务的数据库重复初始化后保留原始快照，不额外创建迁移备份。"""
        self.assertEqual(self.initialize().returncode, 0)
        store = SQLiteWorkerStore(self.database)
        run_id = submit_task(store, "existing", now=1000)
        before = store.get(run_id)
        result = self.initialize()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(store.get(run_id), before)
        self.assertFalse((self.root / "backups").exists())

    def test_incompatible_table_is_rejected_without_rebuilding_it(self):
        """发现不兼容的旧表时指出缺失字段并退出，原数据库文件保持不变。"""
        # 重复执行建库脚本只补齐缺失的对象，不应接管或重写已有业务数据。
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE workflow_agent_turns (turn_id TEXT)")
            db.execute("INSERT INTO workflow_agent_turns VALUES ('keep')")
        before = self.database.read_bytes()
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invocation_id", result.stderr)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertFalse((self.root / "backups").exists())

    def test_offline_initialization_rejects_missing_turn_id(self):
        """旧表缺少轮次编号时离线初始化明确报出缺列，不能宣称建库成功。"""
        # 模拟已有表缺字段。离线检查应发现问题，避免把损坏的库当作初始化成功。
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE workflow_agent_turns (step_id TEXT)")
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no such column: turn_id", result.stderr)

    def test_reject_another_projects_database_before_any_ddl(self):
        """目标库已包含其他项目的会话表时，在执行任何建表操作前拒绝使用。"""
        # 用一张标记表复现路径填错的情况，不依赖另一个子项目存在。
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE sessions(id INTEGER)")
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("独立数据库", result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("sessions",)])
