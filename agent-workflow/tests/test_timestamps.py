"""用独立旧库演练离线迁移。脚本只接收临时路径，绝不写入开发库。"""

import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_workflow.db_time import TIME_COLUMNS
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore

ROOT = Path(__file__).resolve().parents[1]


class TimestampMigrationTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "old.sqlite3"
        # 只还原旧版时间列和索引，其他业务约束与新库共用，避免维护第二份完整建表 SQL。
        schema = (ROOT / "sql/schema.sql").read_text(encoding="utf-8")
        for name in TIME_COLUMNS:
            check = f" CHECK ({name} IS datetime({name}, '+0 seconds'))"
            schema = schema.replace("TEXT NOT NULL" + check, "INTEGER NOT NULL")
            schema = schema.replace("TEXT" + check, "INTEGER")
        schema = "\n".join(line for line in schema.splitlines()
                           if not line.strip().startswith(("lease_fraction TEXT", "sdk_session_id TEXT")))
        schema = schema.replace("lease_until, lease_fraction, created_at", "lease_until, created_at")
        schema = schema.replace(" AND lease_fraction = '000'", "")
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(schema)
            db.executescript("""
                INSERT INTO workflow_runs (
                    run_id, session_id, submitted_by, request_id, title, criteria, kind, priority,
                    agent, repository, target_branch, status, created_at, updated_at
                ) VALUES (17, 's', 'tester', 'r', '迁移', '保留租约', '测试', '中',
                          'Code Agent', 'agent-demo', 'main', 'EXECUTING', 0, 1011);
                INSERT INTO workflow_steps (
                    run_id, step_id, kind, status, owner, epoch, lease_until, created_at, updated_at
                ) VALUES (17, 'execute-1', 'EXECUTE', 'RUNNING', 'A', 1, 1234, 0, 1011);
                UPDATE sqlite_sequence SET seq = 20 WHERE name = 'workflow_runs';
            """)

    def migrate(self):
        return subprocess.run(
            [sys.executable, str(ROOT / "infra/migrate_timestamps.py"), "--database", str(self.path)],
            text=True, capture_output=True, timeout=15,
        )

    def test_backup_conversion_and_exact_lease_boundary(self):
        # 第二次执行应无副作用，备份中的毫秒值必须仍可恢复。
        for _ in range(2):
            result = self.migrate()
            self.assertEqual(result.returncode, 0, result.stderr)
        backup, = (self.path.parent / "backups").glob("*.sqlite3")
        with closing(sqlite3.connect(backup)) as original:
            self.assertEqual(original.execute("SELECT lease_until FROM workflow_steps").fetchone(), (1234,))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT run_id, created_at, updated_at FROM workflow_runs").fetchone(),
                             (17, "1970-01-01 08:00:00", "1970-01-01 08:00:01"))
            self.assertEqual(db.execute("SELECT owner, epoch, lease_until, lease_fraction FROM workflow_steps").fetchone(),
                             ("A", 1, "1970-01-01 08:00:01", "234"))
            self.assertEqual(db.execute("SELECT seq FROM sqlite_sequence WHERE name='workflow_runs'").fetchone(), (20,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        # 即使数据库里显示的是同一秒，差 1 毫秒也不能提前接管。
        store = SQLiteWorkerStore(self.path)
        self.assertIsNone(store.next_step(now=1233))
        self.assertEqual(store.next_step(now=1234).lease_until, 1234)
        self.assertEqual(store.claim(17, "execute-1", "B", now=1234, ttl=500).epoch, 2)

    def test_invalid_old_value_rolls_back_all_tables(self):
        # SQLite 的旧 INTEGER 列允许写入非数字字符串，转换步骤失败时任务表也应恢复。
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE workflow_steps SET lease_until='bad'")
        self.assertNotEqual(self.migrate().returncode, 0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT updated_at FROM workflow_runs").fetchone(), (1011,))
            self.assertEqual(db.execute("SELECT lease_until FROM workflow_steps").fetchone(), ("bad",))
            self.assertNotIn("lease_fraction", {row[1] for row in db.execute("PRAGMA table_info(workflow_steps)")})
