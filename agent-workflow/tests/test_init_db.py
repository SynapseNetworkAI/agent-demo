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

    def test_column_descriptions_match_every_business_column(self):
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

    def test_adds_sdk_receipt_to_existing_database_and_keeps_first_binding(self):
        # 还原旧版复合主键，连同早期没有 sdk_session_id 的情况一起测试。
        schema = (self.script.parents[1] / "sql/schema.sql").read_text(encoding="utf-8")
        schema = "\n".join(line for line in schema.splitlines() if not line.strip().startswith(
            ("max_attempts INTEGER", "next_retry_at TEXT", "CHECK (next_retry_at IS NULL")
        ))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript(schema)
            db.executescript("""
                DROP VIEW column_descriptions;
                DROP TABLE workflow_agent_turns;
                CREATE TABLE workflow_agent_turns (
                    run_id INTEGER, step_id TEXT, turn_id TEXT NOT NULL UNIQUE, epoch INTEGER,
                    status TEXT, external_turn INTEGER, prompt_chars INTEGER, answer_chars INTEGER,
                    started_at TEXT, completed_at TEXT, PRIMARY KEY(run_id, step_id)
                );
                INSERT INTO workflow_runs(session_id, external_session_id, harness_profile, submitted_by,
                    request_id, title, criteria, kind, priority, agent, repository, target_branch,
                    created_at, updated_at)
                VALUES ('wf17','sdk17','ds_v1','tester','r','检查','通过','测试','中','Code Agent',
                        'agent-demo','main','2026-12-25 09:00:00','2026-12-25 09:00:00');
                INSERT INTO workflow_steps(run_id, step_id, kind, created_at, updated_at)
                    SELECT run_id,'execute-1','EXECUTE',created_at,updated_at FROM workflow_runs;
                INSERT INTO workflow_agent_turns(run_id, step_id, turn_id, epoch, status, prompt_chars, started_at)
                    SELECT run_id,step_id,'track',1,'STARTED',2,created_at FROM workflow_steps;
                INSERT INTO workflow_steps(run_id, step_id, kind, created_at, updated_at)
                    SELECT run_id,'execute-2','EXECUTE',created_at,updated_at FROM workflow_runs;
                INSERT INTO workflow_agent_turns
                    SELECT run_id,'execute-2','confirmed',3,'COMPLETED',7,2,3,created_at,updated_at FROM workflow_runs;
            """)
        for _ in range(2):
            result = self.initialize()
            self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("""
                SELECT session_id, external_session_id, sdk_session_id, t.status, t.invocation_id,
                       t.turn_id, t.attempt_no, t.epoch, t.harness_profile, t.worker_id, t.external_turn
                FROM workflow_runs JOIN workflow_agent_turns t USING (run_id) ORDER BY t.step_id
            """).fetchall(), [
                ("wf17", "sdk17", "sdk17", "STARTED", "track", None, 1, 1, "ds_v1", None, None),
                ("wf17", "sdk17", "sdk17", "COMPLETED", "confirmed", "confirmed", 1, 3, "ds_v1", None, 7),
            ])
            self.assertEqual(db.execute("SELECT DISTINCT max_attempts, next_retry_at FROM workflow_steps")
                             .fetchall(), [(3, None)])
        # 第二次运行无需重建或再备份。备份必须保留旧版尚未确认的临时编号。
        backup, = (self.root / "backups").glob("*.sqlite3")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT turn_id FROM workflow_agent_turns WHERE status='STARTED'")
                             .fetchone(), ("track",))

    def test_offline_initialization_rejects_missing_turn_id(self):
        # 模拟已有表缺字段。离线检查应发现问题，避免把损坏的库当作初始化成功。
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE workflow_agent_turns (step_id TEXT)")
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no such column: turn_id", result.stderr)

    def test_reject_another_projects_database_before_any_ddl(self):
        # 用一张标记表复现路径填错的情况，不依赖另一个子项目存在。
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE sessions(id INTEGER)")
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("独立数据库", result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("sessions",)])
