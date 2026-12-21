import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_core.contracts import Message
from agent_core.session.in_memory import InMemorySession
from agent_core.session.sqllite import SQLiteSessionStore, SessionConflictError


class SQLiteSessionStoreTests(unittest.TestCase):
    def test_reopen_and_continue(self):
        session = InMemorySession()
        session.append(Message("system", "只使用模拟数据"))
        session.append(Message("user", "磁盘还剩多少？\n请用 GiB 回答。"))
        session.append(Message("assistant", "{}", "c1", "disk", '{"role":"assistant"}'))
        result = Message("tool", '{"free_gib":5}', "c1", "disk")
        session.append(result)
        original = session.snapshot()

        with TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "sessions.sqlite3"
            with SQLiteSessionStore(path) as store:
                store.save(session)
                store.save(session)

            with SQLiteSessionStore(path) as store:
                restored = store.load(session.session_id)
                assert restored is not None
                self.assertEqual(restored.session_id, session.session_id)
                self.assertEqual(restored.snapshot(), original)
                self.assertEqual(restored.tool_result("c1"), result)
                self.assertIsNone(restored.tool_result("missing"))
                restored.append(Message("assistant", "还有 5 GiB"))
                store.save(restored)
                updated = store.load(session.session_id)
                assert updated is not None
                self.assertEqual(updated.snapshot(), original + (Message("assistant", "还有 5 GiB"),))

    def test_missing_empty_and_independent_sessions(self):
        with SQLiteSessionStore(":memory:") as store:
            a = InMemorySession("Cliff's session")
            b = InMemorySession()
            self.assertIsNone(store.load(a.session_id))
            store.save(a)
            store.save(b)
            a.append(Message("user", "第一条"))
            store.save(a)
            for session in (a, b):
                restored = store.load(session.session_id)
                assert restored is not None
                self.assertEqual(restored.snapshot(), session.snapshot())

    def test_only_new_rows_are_written(self):
        # total_changes 统计本连接增删改的总行数，能识别先删除再插入的全量重写。
        with SQLiteSessionStore(":memory:") as store:
            session = InMemorySession()
            for i in range(1000):
                session.append(Message("user", str(i)))
            store.save(session)
            baseline = store._db.total_changes
            store.save(session)
            self.assertEqual(store._db.total_changes - baseline, 0)

            restored = store.load(session.session_id)
            assert restored is not None
            restored.append(Message("user", "继续"))
            restored.append(Message("assistant", "好的"))
            store.save(restored)
            self.assertEqual(store._db.total_changes - baseline, 2)
            store.save(restored)
            self.assertEqual(store._db.total_changes - baseline, 2)

    def test_concurrent_writers_cannot_overwrite_newer_history(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite3"
            with SQLiteSessionStore(path) as first, SQLiteSessionStore(path) as second:
                original = InMemorySession("shared")
                original.append(Message("user", "问题"))
                first.save(original)
                stale = second.load("shared")
                assert stale is not None

                original.append(Message("assistant", "先提交的回答"))
                first.save(original)
                # 旧快照、同长度分叉、较长分叉都不能覆盖或拼接到别人的答案上。
                for extra in (None, "另一个回答", "后续问题"):
                    if extra is not None:
                        stale.append(Message("assistant", extra))
                    with self.assertRaises(SessionConflictError):
                        second.save(stale)
                fresh = second.load("shared")
                assert fresh is not None
                self.assertEqual(fresh.snapshot(), original.snapshot())
                fresh.append(Message("user", "再问一次"))
                second.save(fresh)
                self.assertEqual(second._db.total_changes, 1)

    def test_detached_snapshot_with_same_prefix_can_continue(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite3"
            session = InMemorySession()
            session.append(Message("user", "第一条"))
            with SQLiteSessionStore(path) as store:
                store.save(session)
            # 原对象交给新连接时没有可复用的进度，需核对数据库中的前缀。
            session.append(Message("assistant", "第二条"))
            with SQLiteSessionStore(path) as store:
                store.save(session)
                self.assertEqual(store._db.total_changes, 1)
                restored = store.load(session.session_id)
                assert restored is not None
                self.assertEqual(restored.snapshot(), session.snapshot())

    def test_failed_append_preserves_previous_snapshot(self):
        with SQLiteSessionStore(":memory:") as store:
            session = InMemorySession()
            session.append(Message("user", "已保存"))
            store.save(session)
            original = session.snapshot()
            # 第二条新增消息写入失败，第一条新增消息也应一起回滚。
            session.append(Message("assistant", "同一批中合法的消息"))
            session.append(Message("invalid", "错误消息"))  # type: ignore[arg-type]
            with self.assertRaises(sqlite3.IntegrityError):
                store.save(session)
            restored = store.load(session.session_id)
            assert restored is not None
            self.assertEqual(restored.snapshot(), original)
