"""用临时 SQLite 文件验证按轮提交、并发写入和异常恢复，不请求真实模型。"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from agent_core.config import SessionConfig
from agent_core.contracts import Answer, Call, Message
from agent_core.engine import run
from agent_core.session import SessionManager
from agent_core.session.sqllite import SQLiteSessionStore, SessionConflictError

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


def turn(tid: str) -> tuple[Message, ...]:
    """构造包含一次本地工具调用的完整轮次。"""
    return (
        Message("user", "磁盘空间？", turn_id=tid),
        Message("assistant", "{}", tid + "-call", "disk", '{"args": {}}', turn_id=tid),
        Message("tool", "10 GB", tid + "-call", "disk", turn_id=tid),
        Message("assistant", "还剩 10 GB", turn_id=tid),
    )


class TurnStoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "turns.sqlite3"
        prepare_database(self.path)
        self.sessions = SessionManager(SessionConfig("sqlite", self.path, True))

    def read(self, sid="study"):
        with SQLiteSessionStore(self.path) as store:
            session = store.load(sid)
            return session.snapshot() if session is not None else ()

    def test_replay_after_reopen_and_later_turn(self):
        first, second = turn("a"), turn("b")
        with SQLiteSessionStore(self.path) as store:
            store.save_turn("study", "a", first, expected_position=0)
            store.save_turn("study", "b", second, expected_position=4)
        with SQLiteSessionStore(self.path) as store:
            # 先查重复，再检查历史长度。上一轮的重试此时仍然有效。
            store.save_turn("study", "a", first, expected_position=0)
            self.assertEqual(store._db.total_changes, 0)
            for changed in (
                first[:-1] + (replace(first[-1], text="不同回答"),),
                (first[0], replace(first[1], raw_message="其他扩展字段"), *first[2:]),
                (first[0], first[-1]),
            ):
                with self.assertRaises(SessionConflictError):
                    store.save_turn("study", "a", changed)
            # 另一会话可以使用同名轮次，查重范围是 (session_id, turn_id)。
            store.save_turn("other", "a", first)
        self.assertEqual(self.read(), first + second)
        self.assertEqual(self.read("other"), first)

    def test_incomplete_or_mixed_turn_never_writes(self):
        batch = turn("t")
        invalid = [
            (), batch[:1], batch[:-1], batch[1:], (batch[0], batch[-1], batch[-1]),
            (*batch[:-1], replace(batch[-1], turn_id="other")),
            (batch[0], batch[1], replace(batch[2], call_id="bad"), batch[3]),
            (*batch[:3], *batch[1:]),
        ]
        with SQLiteSessionStore(self.path) as store:
            for messages in invalid:
                with self.subTest(messages=messages), self.assertRaises(ValueError):
                    store.save_turn("study", "t", messages)
            with self.assertRaises(ValueError):
                store.save_turn("study", " ", turn(" "))
            with self.assertRaises(ValueError):
                store.save_turn(" ", "t", batch)
            self.assertIsNone(store.load("study"))

    def test_rollback_and_retry_without_executing_the_tool_again(self):
        first, second = turn("a"), turn("b")
        with SQLiteSessionStore(self.path) as store:
            store.save_turn("study", "a", first)
            store._db.execute("""
                CREATE TRIGGER fail_insert BEFORE INSERT ON messages
                WHEN NEW.position = 6
                BEGIN SELECT RAISE(ABORT, '模拟写入中断'); END
            """)
            with self.assertRaises(sqlite3.IntegrityError):
                store.save_turn("study", "b", second, expected_position=4)
            self.assertEqual(self.read(), first)
            store._db.execute("DROP TRIGGER fail_insert")
            store.save_turn("study", "b", second, expected_position=4)
            store.save_turn("study", "b", second, expected_position=4)
        self.assertEqual(self.read(), first + second)

    def test_manager_only_reads_new_tail_and_saves_all_complete_turns(self):
        with SQLiteSessionStore(self.path) as store:
            seed = SessionManager.new("study")
            for i in range(1000):
                seed.append(Message("system", str(i)))
            store.save(seed)

        # 只观察退出 with 时的保存过程。引擎做决策时仍可按需获取完整快照。
        with patch.object(SQLiteSessionStore, "save", side_effect=AssertionError("不应保存全量快照")):
            with self.sessions.open("study") as session:
                for message in turn("a") + turn("b"):
                    session.append(message)
                snapshot = self.enterContext(patch.object(session, "snapshot", wraps=session.snapshot))
        snapshot.assert_called_once_with(1000)
        self.assertEqual(self.read(), seed.snapshot() + turn("a") + turn("b"))

    def test_model_failure_saves_no_partial_turn(self):
        model = Mock()
        model.decide.side_effect = [Answer("上次成功"), Call("c1", "disk", "{}"), RuntimeError("模型失败")]
        tool = Mock(return_value="10 GB")
        with self.sessions.open("study") as session:
            run("第一问", model, {}, session=session)
            first = session.snapshot()
        with self.assertRaisesRegex(RuntimeError, "模型失败"), patch("builtins.print"):
            with self.sessions.open("study") as session:
                run("第二问", model, {"disk": tool}, session=session)
        tool.assert_called_once_with()
        self.assertEqual(self.read(), first)

    def test_caught_error_does_not_commit_half_a_turn(self):
        # 即便调用方吞掉异常，退出时也不能将只有问题的轮次当成完整问答。
        model = Mock()
        model.decide.side_effect = RuntimeError("模拟模型中断")
        with self.assertRaises(ValueError):
            with self.sessions.open("study") as session:
                with self.assertRaises(RuntimeError):
                    run("未完成", model, {}, session=session)
        self.assertEqual(self.read(), ())

    def test_successful_turn_survives_failure_of_next_commit(self):
        # 同一个 with 正常退出后，第一轮已提交，第二轮在落库时失败。
        with SQLiteSessionStore(self.path) as store:
            store._db.execute("""
                CREATE TRIGGER fail_second BEFORE INSERT ON messages
                WHEN NEW.position = 7
                BEGIN SELECT RAISE(ABORT, '第二轮中断'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "第二轮中断"):
            with self.sessions.open("study") as session:
                for message in turn("a") + turn("b"):
                    session.append(message)
        self.assertEqual(self.read(), turn("a"))

    def test_concurrent_independent_appends_keep_each_turn_together(self):
        # 直接保存独立记录时可省略预期位置，两个写入者应按抢到锁的顺序整轮追加。
        barrier = Barrier(2)

        def worker(tid):
            with SQLiteSessionStore(self.path) as store:
                barrier.wait(timeout=5)
                store.save_turn("study", tid, turn(tid))

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(worker, ["a", "b"]))
        self.assertIn(self.read(), (turn("a") + turn("b"), turn("b") + turn("a")))

    def test_two_connections_retry_same_turn_or_conflict_on_different_content(self):
        batch = turn("same")
        with SQLiteSessionStore(self.path) as store:
            store.save_turn("study", "seed", turn("seed"))

        def worker(messages):
            # sqlite3 连接只在所属线程内使用。两个线程都准备好后再竞争写锁。
            with SQLiteSessionStore(self.path) as store:
                barrier.wait(timeout=5)
                try:
                    store.save_turn("study", "same", messages, expected_position=4)
                    return store._db.total_changes
                except SessionConflictError:
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            barrier = Barrier(2)
            self.assertCountEqual(pool.map(worker, [batch, batch]), [4, 0])
            barrier = Barrier(2)
            changed = (*batch[:-1], replace(batch[-1], text="不同回答"))
            self.assertCountEqual(pool.map(worker, [batch, changed]), [0, "conflict"])
        self.assertEqual(self.read(), turn("seed") + batch)

    def test_stale_agent_turn_cannot_append_to_another_answer(self):
        barrier = Barrier(2)

        def worker(tid):
            try:
                with self.sessions.open("study") as session:
                    # 确保两个请求从同一个空会话开始推理，模拟耗时的模型调用。
                    for message in turn(tid):
                        session.append(message)
                    barrier.wait(timeout=5)
                return tid
            except SessionConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, ["a", "b"]))
        self.assertEqual(results.count("conflict"), 1)
        winner = next(t for t in results if t != "conflict")
        self.assertEqual(self.read(), turn(winner))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
