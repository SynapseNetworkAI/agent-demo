"""离线迁移工作流库。备份后用一个事务升级时间列和执行日志，允许重复运行。"""

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from agent_workflow.db_time import TIME_COLUMNS, db_time, lease_parts
if __package__:
    from .init_db import ROOT, database_path
else:
    from init_db import ROOT, database_path


# 只为已知旧版本补列。旧表成功后曾覆盖追踪号，无法还原的原始 UUID 和 Worker 不做猜测。
# 用旧 turn_id 作为迁移后的稳定标识，STARTED 的真实 SDK 轮次仍然未知。
ATTEMPT_DEFAULTS = {
    "invocation_id": "turn_id", "attempt_no": "1", "worker_id": "NULL",
    "harness_profile": "(SELECT harness_profile FROM original.workflow_runs r "
                       "WHERE r.run_id=workflow_agent_turns.run_id)",
    "error_code": "NULL", "error_message": "NULL", "retryable": "0",
    "finish_reason": "NULL", "result_ref": "NULL", "adopted_epoch": "NULL",
}
STEP_DEFAULTS = {"max_attempts": "3", "next_retry_at": "NULL", "purpose": "NULL"}


def columns(db: sqlite3.Connection, table: str) -> dict[str, str]:
    """表名只来自本项目 schema.sql。按列名复制，避免依赖旧库的列顺序。"""
    return {row[1]: row[2].upper() for row in db.execute(f'PRAGMA table_info("{table}")')}


def check_database(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性检查失败")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("工作流外键检查失败")


def backup_database(path: Path) -> Path:
    """调用方已经持有写锁。用单独的只读连接备份，保留原始表结构和数据。"""
    folder = path.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    backup = folder / f"{path.stem}-before-upgrade-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite3"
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
    original_fields = {row[1]: row[2].upper() for row in db.execute(f'PRAGMA original.table_info("{table}")')}
    selected = []
    for name in names:
        if table == "workflow_agent_turns" and name == "turn_id" and "invocation_id" not in original_fields:
            selected.append("CASE WHEN status = 'COMPLETED' THEN turn_id END")
        elif table == "workflow_agent_turns" and name in ATTEMPT_DEFAULTS and name not in original_fields:
            selected.append(ATTEMPT_DEFAULTS[name])
        elif table == "workflow_steps" and name in STEP_DEFAULTS and name not in original_fields:
            selected.append(STEP_DEFAULTS[name])
        elif name == "sdk_session_id" and name not in original_fields:
            selected.append("(SELECT external_session_id FROM original.workflow_runs AS r "
                            "WHERE r.run_id=workflow_agent_turns.run_id)")
        elif name == "lease_fraction" and name not in original_fields:
            selected.append("lease_tail(lease_until)")
        elif name in TIME_COLUMNS and original_fields.get(name) == "INTEGER":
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
        if old == tables:
            print("时间字段与执行日志均已升级，无需重复迁移")
            return
        integer_times = old["workflow_runs"].get("created_at") == "INTEGER"
        for table, fields in tables.items():
            previous = {key: "INTEGER" if integer_times and key in TIME_COLUMNS else kind
                        for key, kind in fields.items() if not (integer_times and key == "lease_fraction")}
            if table == "workflow_agent_turns" and "invocation_id" not in old[table]:
                for name in ATTEMPT_DEFAULTS:
                    previous.pop(name)
            if table == "workflow_steps":
                for name in STEP_DEFAULTS.keys() - old[table].keys():
                    previous.pop(name)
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
    print("时间字段与执行日志迁移完成", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="默认使用 workflow.database")
    args = parser.parse_args()
    migrate(args.database or database_path())
