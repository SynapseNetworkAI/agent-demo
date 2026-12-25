"""一次性离线迁移工作流库。先备份，再在原文件内用一个事务将 Unix 毫秒改为东八区文本。"""

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from agent_workflow.db_time import TIME_COLUMNS, db_time, lease_parts
from init_db import ROOT, database_path


def columns(db: sqlite3.Connection, table: str) -> dict[str, str]:
    """表名只来自本项目 schema.sql。按列名复制，避免依赖旧库的列顺序。"""
    return {row[1]: row[2].upper() for row in db.execute(f'PRAGMA table_info("{table}")')}


def check_database(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性检查失败")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("工作流外键检查失败")


def backup_database(path: Path) -> Path:
    """调用方已经持有写锁。用单独的只读连接做一致性备份，保留迁移前的毫秒值。"""
    folder = path.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    backup = folder / f"{path.stem}-before-time-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite3"
    backup.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(backup)) as dest:
        source.backup(dest)
        check_database(dest)
    print("已保存原库备份", backup)
    return backup


def copy_table(db: sqlite3.Connection, table: str, fields: dict[str, str]) -> None:
    """按列转换。保留隐式 rowid，确保同秒的验收报告和步骤仍可按原顺序查询。"""
    names = list(fields)
    if table != "workflow_runs":  # workflow_runs.run_id 本身就是 rowid 的别名。
        names.insert(0, "rowid")
    original_fields = {row[1] for row in db.execute(f'PRAGMA original.table_info("{table}")')}
    selected = []
    for name in names:
        if name == "sdk_session_id" and name not in original_fields:
            selected.append("(SELECT external_session_id FROM original.workflow_runs AS r "
                            "WHERE r.run_id=workflow_agent_turns.run_id)")
        elif name == "lease_fraction":
            selected.append("lease_tail(lease_until)")
        elif name in TIME_COLUMNS:
            selected.append(f'to_time_text("{name}")')
        else:
            selected.append(f'"{name}"')
    targets = ", ".join(f'"{name}"' for name in names)
    source = f'SELECT {", ".join(selected)} FROM original."{table}"'
    db.execute(f'INSERT INTO main."{table}" ({targets}) {source}')
    # rowid 唯一，双向比对可同时发现数据遗漏、多写或其他字段发生变化。
    actual = f'SELECT {targets} FROM main."{table}"'
    for left, right in ((source, actual), (actual, source)):
        if db.execute(f"{left} EXCEPT {right} LIMIT 1").fetchone():
            raise ValueError(f"{table} 的迁移结果与备份不一致")


def migrate(path: Path) -> None:
    path = path.expanduser().resolve(strict=True)
    with closing(sqlite3.connect(":memory:")) as template, \
            closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        # 在内存中生成新结构，避免 executescript 隐式提交正在迁移的事务。
        template.executescript((ROOT / "sql/schema.sql").read_text(encoding="utf-8"))
        objects = template.execute("""
            SELECT type, name, sql FROM sqlite_master
            WHERE name NOT GLOB 'sqlite_*' ORDER BY rowid
        """).fetchall()
        tables = {name: columns(template, name) for kind, name, _ in objects if kind == "table"}

        # 工作流的任务与候选相互引用。只在本次离线连接中暂停外键执行，提交前完整核查。
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        existing = set(db.execute("SELECT type, name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"))
        if existing - {(kind, name) for kind, name, _ in objects}:
            raise ValueError("发现额外的表、索引、视图或触发器，请先核对库结构")
        old = {table: columns(db, table) for table in tables}
        if old.get("workflow_runs", {}).get("created_at") == "TEXT" and old != tables:
            raise ValueError("时间列已经转换，请运行 infra/init_db.py 补齐执行凭据")
        if old == tables:
            print("时间字段已经是文本，无需重复迁移")
            return
        for table, fields in tables.items():
            previous = {key: "INTEGER" if key in TIME_COLUMNS else kind
                        for key, kind in fields.items() if key != "lease_fraction"}
            if "sdk_session_id" not in old[table]:
                previous.pop("sdk_session_id", None)
            if old[table] != previous:
                raise ValueError(f"{table} 与原版工作流表结构不一致，已停止迁移")

        backup = backup_database(path)
        db.execute("ATTACH DATABASE ? AS original", (backup.as_uri() + "?mode=ro",))
        db.create_function("to_time_text", 1, lambda ms: None if ms is None else db_time(ms))
        db.create_function("lease_tail", 1, lambda ms: "000" if ms is None else lease_parts(ms)[1])
        # 从此处到检查完成属于同一事务。任何错误都回滚到原表和原数据。
        db.execute("DROP VIEW IF EXISTS main.column_descriptions")
        for table in tables:
            db.execute(f'DROP TABLE main."{table}"')
        for _, _, ddl in objects:
            db.execute(ddl)
        for table, fields in tables.items():
            copy_table(db, table, fields)
        # 已删除的任务号也不能在迁移后被重新分配。
        db.execute("DELETE FROM main.sqlite_sequence WHERE name='workflow_runs'")
        db.execute("INSERT INTO main.sqlite_sequence SELECT * FROM original.sqlite_sequence WHERE name='workflow_runs'")
        check_database(db)
    print("时间字段迁移完成", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="默认使用 workflow.database")
    args = parser.parse_args()
    migrate(args.database or database_path())
