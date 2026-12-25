"""工作流独立管理连接。只打开任务库，原始对话由对应 SDK 持有。"""

import sqlite3
from pathlib import Path


def open_database(path: Path) -> sqlite3.Connection:
    """只负责打开现有任务库并配置连接。建表和结构校验交给 infra/init_db.py。"""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"请先用 infra/init_db.py 离线初始化 {path}")
    # mode=rw 防止文件被移走后意外创建空库。
    db = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)
    try:
        # 外键约束按连接生效，每条新连接都要开启。
        db.execute("PRAGMA foreign_keys = ON")
    except sqlite3.Error:
        db.close()
        raise
    return db
