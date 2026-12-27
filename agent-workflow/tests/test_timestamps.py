"""使用当前表结构验证东八区时间文本和毫秒级租约边界。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_workflow.db_time import db_time, lease_parts, unix_ms
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class TimestampTests(unittest.TestCase):
    def test_text_time_preserves_whole_seconds(self):
        """数据库时间采用东八区可读文本，普通时间保留到秒，租约另存三位毫秒尾数。"""
        self.assertEqual(db_time(0), "1970-01-01 08:00:00")
        self.assertEqual(unix_ms(db_time(1234)), 1000)
        self.assertEqual(lease_parts(1007), ("1970-01-01 08:00:01", "007"))

    def test_exact_lease_boundary(self):
        """租约到期前一毫秒不可接管，恰好到期时允许新 Worker 领取并递增代次。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "workflow.sqlite3"
        prepare_database(path)
        store = SQLiteWorkerStore(path)
        run_id = submit_task(store, "lease", now=0)
        first = store.claim(run_id, "execute-1", "A", now=1000, ttl=234)
        self.assertEqual(first.lease_until, 1234)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT created_at, updated_at FROM workflow_runs").fetchone(),
                             ("1970-01-01 08:00:00", "1970-01-01 08:00:01"))
            self.assertEqual(db.execute("SELECT lease_until, lease_fraction FROM workflow_steps").fetchone(),
                             ("1970-01-01 08:00:01", "234"))

        # 即使数据库里显示的是同一秒，差 1 毫秒也不能提前接管。
        self.assertIsNone(store.next_step(now=1233))
        self.assertEqual(store.next_step(now=1234).lease_until, 1234)
        self.assertEqual(store.claim(run_id, "execute-1", "B", now=1234, ttl=500).epoch, 2)
