"""工作流运行时的连接行为。所有测试使用独立临时文件。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_workflow.database import open_database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "工作流.sqlite3"

    def test_missing_file_is_not_created(self):
        """运行时连接不存在的工作流库要明确报错，不允许 SQLite 隐式创建空文件。"""
        with self.assertRaises(FileNotFoundError):
            open_database(self.path)
        self.assertFalse(self.path.exists())

    def test_connect_only_enables_foreign_keys(self):
        """连接已有库时只启用外键检查，不执行建表或改表操作。"""
        # 故意只创建空文件。若连接时提前查询任何工作流表，这里就会报错。
        self.path.touch()
        statements = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with patch("agent_workflow.database.sqlite3.connect", side_effect=traced_connect):
            with closing(open_database(self.path)) as db:
                # 在测试自身执行查询前，核对连接期间发出的全部 SQL。
                self.assertEqual(statements, ["PRAGMA foreign_keys = ON"])
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))
                self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])
