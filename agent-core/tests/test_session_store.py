import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_core.contracts import Message
from agent_core.session.in_memory import InMemorySession
from agent_core.session.sqllite import SQLiteSessionStore, SessionConflictError

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


class SQLiteSessionStoreTests(unittest.TestCase):
    def prepared_path(self) -> Path:
        """每个测试使用离线建好的独立数据库，关闭连接后由测试框架删除。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        prepare_database(path)
        return path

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
            prepare_database(path)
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
        with SQLiteSessionStore(self.prepared_path()) as store:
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
        with SQLiteSessionStore(self.prepared_path()) as store:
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
            # 手工快照允许无 turn_id 的消息，仍然只插入原有 1000 条之后的新增行。
            store.save(restored)
            self.assertEqual(store._db.total_changes - baseline, 2)
            store.save(restored)
            self.assertEqual(store._db.total_changes - baseline, 2)

    def test_failed_save_can_retry_the_same_batch(self):
        with SQLiteSessionStore(self.prepared_path()) as store:
            session = InMemorySession("retry")
            session.append(Message("user", "旧消息"))
            store.save(session)
            session.append(Message("user", "新问题"))
            session.append(Message("assistant", "新回答"))

            # 在第二条新增消息处模拟临时故障，回滚后直接重试同一个会话对象。
            store._db.execute("""
                CREATE TRIGGER fail_once BEFORE INSERT ON messages
                WHEN NEW.position = 2
                BEGIN SELECT RAISE(ABORT, '模拟写入失败'); END
            """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "模拟写入失败"):
                store.save(session)
            store._db.execute("DROP TRIGGER fail_once")
            self.assertEqual(store._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1)
            store.save(session)
            restored = store.load("retry")
            assert restored is not None
            self.assertEqual(restored.snapshot(), session.snapshot())

    def test_concurrent_writers_cannot_overwrite_newer_history(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite3"
            prepare_database(path)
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
            prepare_database(path)
            session = InMemorySession()
            session.append(Message("user", "第一问", turn_id="t1"))
            session.append(Message("assistant", "第一答", turn_id="t1"))
            with SQLiteSessionStore(path) as store:
                store.save(session)
            # 跨连接提交的完整快照先核对历史，再追加第二个完整轮次。
            session.append(Message("user", "第二问", turn_id="t2"))
            session.append(Message("assistant", "第二答", turn_id="t2"))
            with SQLiteSessionStore(path) as store:
                store.save(session)
                self.assertEqual(store._db.total_changes, 2)
                restored = store.load(session.session_id)
                assert restored is not None
                self.assertEqual(restored.snapshot(), session.snapshot())

    def test_identical_text_with_different_turn_id_is_a_conflict(self):
        # 两个写入者对同一会话提出了相同的问题，不能把不同轮次拼成一轮。
        with SQLiteSessionStore(self.prepared_path()) as store:
            first = InMemorySession("shared")
            first.append(Message("user", "你好", turn_id="t1"))
            first.append(Message("assistant", "你好！", turn_id="t1"))
            store.save(first)
            other = InMemorySession("shared")
            other.append(Message("user", "你好", turn_id="t2"))
            other.append(Message("assistant", "你好！", turn_id="t2"))
            with self.assertRaises(SessionConflictError):
                store.save(other)
            restored = store.load("shared")
            assert restored is not None
            self.assertEqual(restored.snapshot(), first.snapshot())

    def test_failed_append_preserves_previous_snapshot(self):
        with SQLiteSessionStore(self.prepared_path()) as store:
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
