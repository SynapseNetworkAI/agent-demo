"""在测试准备阶段离线初始化临时数据库，复用项目唯一的建表脚本。"""

import sqlite3
from contextlib import closing
from pathlib import Path


def prepare_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = Path(__file__).resolve().parents[1] / "sql" / "schema.sql"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(schema.read_text(encoding="utf-8"))
