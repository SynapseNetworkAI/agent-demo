"""离线创建工作流任务、步骤与执行凭据表。启动程序只打开已建好的数据库。"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def database_path() -> Path:
    """复用本项目配置加载器，使离线建库与运行时的相对路径、环境变量保持一致。"""
    from agent_workflow.config import load_settings

    return load_settings().database


def initialize(target: Path) -> None:
    """创建缺失的表和索引，刷新字段说明。重复执行保留已有业务数据。"""
    target = target.expanduser().resolve()
    schema = (ROOT / "sql/schema.sql").read_text(encoding="utf-8")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not target.exists():
        target.touch(exist_ok=False, mode=0o600)
    with closing(sqlite3.connect(target)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables.intersection({"sessions", "messages", "context_summaries"}):
            raise ValueError("检测到自研会话表，请为 agent-workflow 指定独立数据库")
        # 只初始化当前表结构。已有表先确认关键字段，避免在不兼容的数据库上执行 DDL。
        required = {
            "workflow_runs": "harness_profile, external_session_id",
            "workflow_steps": "purpose, max_attempts, next_retry_at",
            "workflow_agent_turns": "turn_id, invocation_id, attempt_no, sdk_session_id",
        }
        for table, columns in required.items():
            if table in tables:
                db.execute(f"SELECT {columns} FROM {table} LIMIT 0")

        db.executescript(schema)
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("数据库完整性检查失败，请核查数据库")
    print("已完成离线建表与完整性检查", target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="指定独立练习库，默认读取 workflow.data_root 下的 workflow.sqlite3")
    args = parser.parse_args()
    initialize(args.database or database_path())
