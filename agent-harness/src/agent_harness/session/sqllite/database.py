"""运行时只打开已用 sql/schema.sql 离线初始化的 SQLite 数据库。"""

import sqlite3
from pathlib import Path


def open_database(path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    """会话与摘要各自持有连接，由调用方负责关闭。"""
    database = Path(path).expanduser().resolve()
    if not database.is_file():
        raise FileNotFoundError(f"找不到会话数据库 {database}，请先用 sql/schema.sql 离线初始化")

    # 看板读历史只申请只读连接。两种模式都禁止路径错误时静默创建空库。
    # as_uri 会转义路径中的空格、问号等特殊字符。
    mode = "ro" if read_only else "rw"
    db = sqlite3.connect(f"{database.as_uri()}?mode={mode}", uri=True)
    try:
        # 外键检查是连接级设置，初始化脚本中的 PRAGMA 仅对当时的连接生效。
        db.execute("PRAGMA foreign_keys = ON")
        # 在执行工具或调用模型前发现缺表、缺索引。这里只读元数据。
        objects = set(db.execute("SELECT type, name FROM sqlite_master"))
        required = {
            ("table", "sessions"), ("table", "messages"),
            ("table", "context_summaries"), ("index", "unique_turn_question"),
        }
        missing = sorted(name for _, name in required - objects)
        if missing:
            raise sqlite3.OperationalError(
                f"数据库 {database} 缺少 {', '.join(missing)}，请先执行 sql/schema.sql"
            )
    except sqlite3.Error:
        db.close()
        raise
    return db
