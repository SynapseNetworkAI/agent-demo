"""用 SQLite 增量保存会话消息，支持关闭数据库后重新加载。"""

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager
from itertools import chain, groupby
from pathlib import Path

from ...config import load_settings
from ...contracts import Message
from ..session import Session
from ..store import SessionStore, restore_session, validate_turn


class SessionConflictError(RuntimeError):
    """内存与数据库中的会话历史不一致，需要重新加载。"""


class SQLiteSessionStore(SessionStore, AbstractContextManager["SQLiteSessionStore"]):
    """单连接存储。每次 save_turn 只为一轮问答开启写事务。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        # 引擎传入已解析的路径。单独使用存储类时也遵循统一配置。
        if db_path is None:
            db_path = load_settings().session.database
        if str(db_path) != ":memory:":
            db_path = Path(db_path).expanduser()
            db_path.parent.mkdir(parents=True, exist_ok=True)

        self._db = sqlite3.connect(db_path)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            # session_id 标识会话，turn_id 标识一次提问，position 在整段会话内连续递增。
            # 会话级系统消息可不属于某一轮。独立的会话表也允许保存空会话。
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    position INTEGER NOT NULL,
                    turn_id TEXT,
                    role TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
                    text TEXT NOT NULL,
                    call_id TEXT,
                    tool_name TEXT,
                    raw_message TEXT,
                    PRIMARY KEY (session_id, position)
                );
                -- 每轮只有一条用户提问。只索引这一行，允许工具和回答共用相同的轮次 ID。
                CREATE UNIQUE INDEX IF NOT EXISTS unique_turn_question
                    ON messages(session_id, turn_id) WHERE role = 'user' AND turn_id IS NOT NULL;
            """)
        except sqlite3.Error:
            self.close()
            raise

    def save_turn(self, session_id: str, turn_id: str, messages: tuple[Message, ...],
                  *, expected_position: int | None = None) -> None:
        """原子提交一轮。重试同一轮不重复写入，内容不同或历史过期时拒绝拼接。"""
        if not session_id.strip():
            raise ValueError("会话 ID 不能为空")
        validate_turn(turn_id, messages)
        with self._db:
            # 锁只覆盖查重、检查位置和写入。调用模型、执行工具时不占用写锁。
            self._db.execute("BEGIN IMMEDIATE")
            if self._already_saved(session_id, turn_id, messages):
                return

            start = self._next_position(session_id)
            # 两个请求可能读到同一份历史。排队拿到写锁后，仍需确认历史未变。
            if expected_position is not None and start != expected_position:
                raise SessionConflictError("会话已被其他请求更新，请重新加载后再提问")
            self._insert_messages(session_id, start, messages)

    def _already_saved(self, sid: str, turn_id: str, messages: tuple[Message, ...]) -> bool:
        """先判断是否为原样重试，即使后续已有其他轮次也能安全确认。"""
        question = self._db.execute(
            "SELECT position FROM messages WHERE session_id = ? AND turn_id = ? AND role = 'user'",
            (sid, turn_id),
        ).fetchone()
        if question is None:
            return False

        # 只在重试时读取原文。按主键从问题位置读取，最多多看一条以识别长度差异。
        start = question[0]
        rows = self._db.execute(
            """SELECT position, turn_id, role, text, call_id, tool_name, raw_message
               FROM messages WHERE session_id = ? AND position BETWEEN ? AND ? AND turn_id = ?
               ORDER BY position""",
            (sid, start, start + len(messages), turn_id),
        )
        saved = tuple(self._read_messages(rows, start=start))
        if saved != messages:
            raise SessionConflictError(f"轮次 {turn_id} 已保存，但消息内容不同")
        return True

    def save(self, session: Session) -> None:
        """显式导入完整快照。手工追加的无轮次消息也可保存，代价是核对历史前缀。"""
        sid = session.session_id
        messages = session.snapshot()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            start = self._next_position(sid)
            if start:
                self._check_prefix(sid, messages, start)
            # 快照必须按原顺序衔接已有记录，不能把已提交的轮次再拼到末尾。
            for turn_id, group in groupby(messages[start:], key=lambda m: m.turn_id):
                batch = tuple(group)
                if turn_id is not None:
                    validate_turn(turn_id, batch)
                    if self._already_saved(sid, turn_id, batch):
                        raise SessionConflictError("同一个轮次不能在会话中出现两次")
                self._insert_messages(sid, start, batch)
                start += len(batch)

    def _next_position(self, sid: str) -> int:
        """position 从 0 开始。已有 10 条时，最后一条是 9，下一条从 10 开始。"""
        row = self._db.execute(
            "SELECT position FROM messages WHERE session_id = ? ORDER BY position DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if row is not None:
            return row[0] + 1

        # 新会话和已保存的空会话都从 0 开始。单独保留会话行，方便 load 区分两者。
        self._db.execute(
            "INSERT INTO sessions(session_id) VALUES (?) ON CONFLICT(session_id) DO NOTHING",
            (sid,),
        )
        return 0

    def _insert_messages(self, sid: str, start: int, pending: tuple[Message, ...]) -> None:
        """每条消息占用一个位置，工具请求和结果共用 call_id，但位置各自独立。"""
        rows = (
            (sid, position, m.turn_id, m.role, m.text, m.call_id, m.tool_name, m.raw_message)
            for position, m in enumerate(pending, start=start)
        )
        self._db.executemany(
            """INSERT INTO messages
               (session_id, position, turn_id, role, text, call_id, tool_name, raw_message)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    def _check_prefix(self, sid: str, messages: tuple[Message, ...], start: int) -> None:
        """核对手工快照的历史前缀。相同文本也可能来自不同轮次。"""
        if len(messages) < start:
            raise SessionConflictError("数据库中的会话已有更新，请重新加载")
        rows = self._db.execute(
            """SELECT position, turn_id, role, text, call_id, tool_name, raw_message
               FROM messages WHERE session_id = ? ORDER BY position""",
            (sid,),
        )
        for index, stored in enumerate(self._read_messages(rows)):
            if messages[index] != stored:
                raise SessionConflictError("同一会话存在不同的历史消息，请重新加载")

    def load(self, session_id: str) -> Session | None:
        """一次查询取回完整历史，交给会话层恢复可继续追加的会话。"""
        rows = self._db.execute(
            """SELECT m.position, m.turn_id, m.role, m.text, m.call_id, m.tool_name, m.raw_message
               FROM sessions AS s
               LEFT JOIN messages AS m ON m.session_id = s.session_id
               WHERE s.session_id = ?
               ORDER BY m.position""",
            (session_id,),
        )
        first = rows.fetchone()
        if first is None:
            return None
        if first[0] is None:
            # LEFT JOIN 匹配到会话，但没有消息。
            return restore_session(session_id, ())

        # fetchone 已取走第一行，接回游标前面就能逐条恢复，无需复制整份历史。
        messages = self._read_messages(chain((first,), rows))
        return restore_session(session_id, messages)

    @staticmethod
    def _read_messages(rows: Iterable[tuple], *, start: int = 0) -> Iterator[Message]:
        """按 position 还原顺序，序号只用于存储，无需传入 Message。"""
        for expected, (position, turn_id, role, text, call_id, tool_name, raw_message) in enumerate(rows, start=start):
            if position != expected:
                raise sqlite3.DatabaseError("会话消息序号不连续")
            # 恢复时沿用原来的轮次，只有新提问才会生成新的 turn_id。
            yield Message(role, text, call_id, tool_name, raw_message, turn_id=turn_id)

    def close(self) -> None:
        """显式释放数据库连接。"""
        self._db.close()

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
