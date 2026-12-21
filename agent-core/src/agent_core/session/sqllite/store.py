"""用 SQLite 增量保存会话消息，支持关闭数据库后重新加载。"""

import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from weakref import WeakKeyDictionary

from ...config import load_settings
from ...contracts import Message
from ..in_memory import InMemorySession
from ..session import Session
from ..store import SessionStore


class SessionConflictError(RuntimeError):
    """内存与数据库中的会话历史不一致，需要重新加载。"""


class SQLiteSessionStore(SessionStore, AbstractContextManager["SQLiteSessionStore"]):
    """单连接存储。建议使用 with 管理连接，每次 save 独立提交。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        # 引擎传入已解析的路径。单独使用存储类时也遵循统一配置。
        if db_path is None:
            db_path = load_settings().session.database
        if str(db_path) != ":memory:":
            db_path = Path(db_path).expanduser()
            db_path.parent.mkdir(parents=True, exist_ok=True)

        # 记录本连接已确认的会话前缀长度。弱引用不会让已结束的会话常驻内存。
        self._saved: WeakKeyDictionary[InMemorySession, tuple[str, int]] = WeakKeyDictionary()
        self._db = sqlite3.connect(db_path)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            # 独立的会话表允许区分「空会话」和「不存在的会话」。
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    session_id TEXT NOT NULL REFERENCES sessions(session_id),
                    position INTEGER NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
                    text TEXT NOT NULL,
                    call_id TEXT,
                    tool_name TEXT,
                    raw_message TEXT,
                    PRIMARY KEY (session_id, position)
                );
            """)
        except sqlite3.Error:
            self.close()
            raise

    def save(self, session: Session) -> None:
        """只追加未保存的消息。历史分叉时拒绝覆盖，调用方需重新加载。"""
        sid = session.session_id
        with self._db:
            # 先取得写锁，再查末尾位置，防止其他连接在读写之间插入消息。
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                """SELECT COALESCE((
                       SELECT position + 1 FROM messages WHERE session_id = ?
                       ORDER BY position DESC LIMIT 1
                   ), 0) FROM sessions WHERE session_id = ?""",
                (sid, sid),
            ).fetchone()
            if row is None:
                # 空会话也需要持久化，后续才能区分空会话与不存在的会话。
                self._db.execute("INSERT INTO sessions(session_id) VALUES (?)", (sid,))
                start = 0
            else:
                start = row[0]

            # InMemorySession 只支持追加，已确认的前缀可以直接跳过。
            if isinstance(session, InMemorySession) and self._saved.get(session) == (sid, start):
                pending = session.snapshot(start)
            else:
                # 跨连接传入的对象或其他写入者已经推进的会话，不能只凭长度判断。
                messages = session.snapshot()
                if start:
                    self._check_prefix(sid, messages, start)
                pending = messages[start:]

            if pending:
                self._db.executemany(
                    """INSERT INTO messages
                       (session_id, position, role, text, call_id, tool_name, raw_message)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    ((sid, i, m.role, m.text, m.call_id, m.tool_name, m.raw_message)
                     for i, m in enumerate(pending, start=start)),
                )

        # 必须在事务成功提交后更新进度，失败回滚时不能跳过未保存的消息。
        if isinstance(session, InMemorySession):
            self._saved[session] = (sid, start + len(pending))

    def _check_prefix(self, sid: str, messages: tuple[Message, ...], start: int) -> None:
        """仅在不能复用进度时，逐行核对原文、工具 ID 以及模型扩展字段。"""
        if len(messages) < start:
            raise SessionConflictError("数据库中的会话已有更新，请重新加载")
        rows = self._db.execute(
            """SELECT position, role, text, call_id, tool_name, raw_message
               FROM messages WHERE session_id = ? ORDER BY position""",
            (sid,),
        )
        for index, row in enumerate(rows):
            if row[0] != index or messages[index] != Message(*row[1:]):
                raise SessionConflictError("同一会话存在不同的历史消息，请重新加载")

    def load(self, session_id: str) -> InMemorySession | None:
        """一次查询恢复会话，按原始顺序重建 Message 对象。"""
        rows = self._db.execute(
            """SELECT m.position, m.role, m.text, m.call_id, m.tool_name, m.raw_message
               FROM sessions AS s
               LEFT JOIN messages AS m ON m.session_id = s.session_id
               WHERE s.session_id = ?
               ORDER BY m.position""",
            (session_id,),
        )
        session = None
        count = 0
        for position, role, text, call_id, tool_name, raw_message in rows:
            if session is None:
                session = InMemorySession(session_id)
            # 空会话的 LEFT JOIN 也会返回一行，但没有实际消息。
            if position is not None:
                if position != count:
                    raise sqlite3.DatabaseError("会话消息序号不连续")
                session.append(Message(role, text, call_id, tool_name, raw_message))
                count += 1
        if session is not None:
            # load 已读取全部历史，下一次 save 可以直接从末尾续写。
            self._saved[session] = (session_id, count)
        return session

    def close(self) -> None:
        """显式释放数据库连接。"""
        self._db.close()

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
