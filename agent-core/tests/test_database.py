"""验证 sql/schema.sql 是唯一建表入口。所有测试只访问临时目录。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_core.contracts import Message
from agent_core.session.sqllite import SQLiteSessionStore
from agent_core.session.sqllite.database import open_database
from agent_core.session.summary_store import SummaryStore

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "有空格 #1" / "chat.sqlite3"

    def test_missing_file_does_not_create_empty_database_or_parent(self):
        with self.assertRaisesRegex(FileNotFoundError, "sql/schema.sql"):
            SQLiteSessionStore(self.path)
        self.assertFalse(self.path.parent.exists())

    def test_runtime_does_not_repair_incomplete_schema(self):
        # 模拟旧库没有摘要表。运行时应提示离线补齐，不能擅自修改数据库。
        prepare_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE context_summaries")
            with self.assertRaisesRegex(sqlite3.OperationalError, "context_summaries.*sql/schema.sql"):
                SQLiteSessionStore(self.path)
            self.assertIsNone(db.execute(
                "SELECT name FROM sqlite_master WHERE name = 'context_summaries'"
            ).fetchone())
        prepare_database(self.path)
        with closing(open_database(self.path)) as db:
            self.assertIsNone(SummaryStore(db, "test").load("chat"))

    def test_reapplying_schema_preserves_messages_and_summary(self):
        prepare_database(self.path)
        turn = (Message("user", "问题", turn_id="t1"), Message("assistant", "回答", turn_id="t1"))
        with SQLiteSessionStore(self.path) as store:
            store.save_turn("chat", "t1", turn)
        with closing(open_database(self.path)) as db:
            saved = SummaryStore(db, "test").save("chat", None, turn, "摘要")
        prepare_database(self.path)
        with SQLiteSessionStore(self.path) as store:
            restored = store.load("chat")
            assert restored is not None
            self.assertEqual(restored.snapshot(), turn)
        with closing(open_database(self.path)) as db:
            self.assertEqual(SummaryStore(db, "test").load("chat"), saved)
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_runtime_never_issues_ddl_even_when_objects_exist(self):
        # 重复执行 IF NOT EXISTS 也不会改变表结构，因此直接记录运行时执行过的语句。
        prepare_database(self.path)
        statements = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with patch("sqlite3.connect", side_effect=traced_connect):
            with SQLiteSessionStore(self.path) as store:
                self.assertIsNone(store.load("chat"))
            with closing(open_database(self.path)) as db:
                self.assertIsNone(SummaryStore(db, "test").load("chat"))
        self.assertTrue(statements)
        self.assertNotRegex("\n".join(statements), r"(?i)\b(CREATE|ALTER|DROP)\b")
