"""只测试摘要检查点存取，不运行模型或增量摘要算法。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_core.contracts import Message
from agent_core.session.sqllite import SQLiteSessionStore
from agent_core.session.summary_store import (
    Checkpoint, MemorySummaryStore, SummaryConflict, SummaryStore, fingerprint,
)

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


class SummaryStoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "chat.sqlite3"
        prepare_database(self.path)
        self.first = (Message("user", "第一问", turn_id="t1"),
                      Message("assistant", "第一答", turn_id="t1"))
        self.second = (Message("user", "第二问", turn_id="t2"),
                       Message("assistant", "第二答", turn_id="t2"))
        with SQLiteSessionStore(self.path) as sessions:
            sessions.save_turn("chat", "t1", self.first)

    def connect(self):
        return self.enterContext(closing(sqlite3.connect(self.path)))

    def test_restore_and_isolate_checkpoints(self):
        with closing(sqlite3.connect(self.path)) as db:
            store = SummaryStore(db, "p1")
            saved = store.save("chat", None, self.first, "记录")
            self.assertEqual(saved, Checkpoint(2, "记录", fingerprint(self.first), 1))
        restored = SummaryStore(self.connect(), "p1")
        self.assertEqual(restored.load("chat"), saved)
        self.assertIsNone(restored.load("other"))
        self.assertIsNone(SummaryStore(self.connect(), "p2").load("chat"))

    def test_stale_copy_and_missing_source_do_not_overwrite(self):
        a = SummaryStore(self.connect(), "p1")
        b = SummaryStore(self.connect(), "p1")
        old = a.save("chat", None, self.first, "第一版")
        prefix = self.first + self.second
        with self.assertRaises(SummaryConflict):
            b.save("chat", old, prefix, "未落库")
        self.assertEqual(a.load("chat"), old)

        with SQLiteSessionStore(self.path) as sessions:
            sessions.save_turn("chat", "t2", self.second)
        with self.assertRaises(SummaryConflict):
            b.save("chat", old, self.second + self.first, "来源改变")
        new = a.save("chat", old, prefix, "第二版")
        self.assertEqual(new.version, 2)
        with self.assertRaises(SummaryConflict):
            b.save("chat", old, prefix, "迟到的写入")
        self.assertEqual(a.load("chat"), new)

    def test_memory_store_does_not_persist_or_overwrite_newer_checkpoint(self):
        store = MemorySummaryStore("p1")
        with self.assertRaises(ValueError):
            store.save("chat", None, self.first, " ")
        saved = store.save("chat", None, self.first, "临时记录")
        self.assertEqual(store.load("chat"), saved)
        with self.assertRaises(ValueError):
            store.save("chat", saved, self.first, "覆盖位置相同")
        with self.assertRaises(SummaryConflict):
            store.save("chat", None, self.first, "过期记录")
        self.assertIsNone(MemorySummaryStore("p1").load("chat"))
        self.assertIsNone(SummaryStore(self.connect(), "p1").load("chat"))
