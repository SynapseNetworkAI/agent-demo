"""工作流独立管理连接。只打开任务库，原始对话由对应 SDK 持有。"""

import sqlite3
from pathlib import Path


def open_database(path: Path) -> sqlite3.Connection:
    """仅打开已离线初始化的库。mode=rw 防止路径错误时创建空文件。"""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"请先用 sql/schema.sql 初始化 {path}")
    db = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        # 只校验本模块读取的字段。不在业务事务里建表或升级已有表。
        db.execute("SELECT harness_profile, external_session_id FROM workflow_runs LIMIT 0")
        db.execute("SELECT turn_id FROM workflow_agent_turns LIMIT 0")
    except sqlite3.Error:
        db.close()
        raise
    return db
