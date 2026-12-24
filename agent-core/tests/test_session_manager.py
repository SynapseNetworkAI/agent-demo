"""从上层的视角验证会话接口，所有数据库都放在临时目录。"""

import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_core.config import SessionConfig
from agent_core.contracts import Answer, Call, Message
from agent_core.engine import run
from agent_core.session import Session, SessionManager

if __package__:  # python -m unittest tests.test_...
    from .sqlite_fixture import prepare_database
else:  # unittest discover -s tests
    from sqlite_fixture import prepare_database


class SessionManagerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = SessionConfig("sqlite", root / "data" / "test.sqlite3", True)

    def test_generated_id_resumes_complete_history(self):
        prepare_database(self.config.database)
        sessions = SessionManager(self.config)
        result = Message("tool", "剩余 10 GiB", "c1", "disk")
        with sessions.open() as session:
            sid = session.session_id
            session.append(Message("user", "查磁盘"))
            session.append(Message("assistant", "{}", "c1", "disk"))
            session.append(result)
            original = session.snapshot()
        with sessions.open(sid) as restored:
            self.assertEqual(restored.snapshot(), original)
            self.assertEqual(restored.tool_result("c1"), result)

    def test_two_questions_with_two_tool_calls_keep_message_order(self):
        prepare_database(self.config.database)
        sessions = SessionManager(self.config)
        model = Mock()
        model.decide.side_effect = [
            Answer("你好！"),
            Call("c1", "disk", "{}"),
            Call("c2", "memory", "{}"),
            Answer("磁盘剩余 10 GiB，内存剩余 4 GiB"),
        ]
        tools = {"disk": Mock(return_value="10 GiB"), "memory": Mock(return_value="4 GiB")}

        # 第一次提问直接回答。再次打开同一会话，第二次提问触发两次本地工具调用。
        with sessions.open("study") as session:
            run("你好", model, tools, session=session)
            first = session.snapshot()[0].turn_id
        with sessions.open("study") as session, patch("builtins.print"):
            self.assertEqual(len(session.snapshot()), 2)
            run("磁盘和内存还剩多少？", model, tools, session=session)
            expected = session.snapshot()
            second = expected[2].turn_id

        # 两次提问共 4 次模型决策、2 次工具调用、8 条消息，只有两个不同的 turn_id。
        assert first and second, "两次提问都需要非空的 turn_id"
        self.assertNotEqual(first, second)
        self.assertEqual(model.decide.call_count, 4)
        tools["disk"].assert_called_once_with()
        tools["memory"].assert_called_once_with()
        with closing(sqlite3.connect(self.config.database)) as db:
            rows = db.execute(
                "SELECT position, turn_id, role, call_id FROM messages WHERE session_id = ? ORDER BY position",
                ("study",),
            ).fetchall()
        self.assertEqual(rows, [
            (0, first, "user", None),
            (1, first, "assistant", None),
            (2, second, "user", None),
            (3, second, "assistant", "c1"),
            (4, second, "tool", "c1"),
            (5, second, "assistant", "c2"),
            (6, second, "tool", "c2"),
            (7, second, "assistant", None),
        ])
        with sessions.open("study") as restored:
            self.assertEqual(restored.snapshot(), expected)
            self.assertEqual(restored.turn_messages(first), expected[:2])
            self.assertEqual(restored.turn_messages(second), expected[2:])

    def test_memory_does_not_share_state_or_create_files(self):
        sessions = SessionManager(replace(self.config, storage="memory"))
        with sessions.open("study") as session:
            session.append(Message("user", "临时消息"))
        with sessions.open("study") as other:
            self.assertEqual(other.snapshot(), ())
        self.assertFalse(self.config.database.parent.exists())

    def test_disabled_save_and_exceptions_preserve_last_success(self):
        sessions = SessionManager(self.config)
        reader = SessionManager(replace(self.config, auto_save=False))
        with reader.open("study") as empty:
            self.assertEqual(empty.snapshot(), ())
        self.assertFalse(self.config.database.exists())

        prepare_database(self.config.database)
        original = Message("user", "保留")
        with sessions.open("study") as session:
            session.append(original)
        with reader.open("study") as session:
            self.assertEqual(session.snapshot(), (original,))
            session.append(Message("user", "只在内存中使用"))
        with self.assertRaisesRegex(RuntimeError, "失败"):
            with sessions.open("study") as session:
                session.append(Message("user", "未完成"))
                raise RuntimeError("失败")
        with sessions.open("study") as session:
            self.assertEqual(session.snapshot(), (original,))

    def test_invalid_id_and_backend_do_not_open_database(self):
        for storage, sid in [("sqlite", "  "), ("memory", ""), ("unknown", "study")]:
            with self.subTest(storage=storage), self.assertRaises(ValueError):
                with SessionManager(replace(self.config, storage=storage)).open(sid):
                    self.fail("无效配置不应进入会话")
        self.assertFalse(self.config.database.exists())

    @patch("agent_core.session.manager.get_settings")
    def test_explicit_config_wins_over_cached_default(self, defaults):
        defaults.return_value.session = replace(self.config, storage="memory")
        explicit = SessionManager(self.config)
        defaults.assert_not_called()
        self.assertEqual(SessionManager().config.storage, "memory")
        self.assertEqual(explicit.config, self.config)
        defaults.assert_called_once_with()

    def test_context_only_changes_model_input(self):
        prepare_database(self.config.database)
        # 上层只接收 Session。模型看到筛选后的快照，保存的仍是完整会话。
        class LatestQuestion:
            def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> tuple[Message, ...]:
                return session.snapshot()[-1:]

        model = Mock()
        model.decide.return_value = Answer("回答")
        sessions = SessionManager(self.config)
        with sessions.open("study") as session:
            session.append(Message("user", "旧问题"))
            session.append(Message("assistant", "旧回答"))
            run("新问题", model, {}, session=session, context_manager=LatestQuestion())
        # 即使只给模型发送本轮问题，也应保留本地分配的轮次 ID。
        turn_id = session.snapshot()[-1].turn_id
        self.assertTrue(turn_id)
        model.decide.assert_called_once_with((Message("user", "新问题", turn_id=turn_id),))
        with sessions.open("study") as restored:
            self.assertEqual([m.text for m in restored.snapshot()], ["旧问题", "旧回答", "新问题", "回答"])
