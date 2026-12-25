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
    """可重复执行。先核对数据库归属，防止误把另一项目的表建进同一个文件。"""
    target = target.expanduser().resolve()
    schema = (ROOT / "sql/schema.sql").read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.touch(exist_ok=False, mode=0o600)
    with closing(sqlite3.connect(target)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables.intersection({"sessions", "messages", "context_summaries"}):
            raise ValueError("检测到自研会话表，请为 agent-workflow 指定独立数据库")
        # 旧表需要转换现有数据。先提示迁移，避免在旧表上创建引用新字段的索引。
        if any(name == "created_at" and kind.upper() == "INTEGER"
               for _, name, kind, *_ in db.execute("PRAGMA table_info(workflow_runs)")):
            raise ValueError("请先离线执行 infra/migrate_timestamps.py，转换历史毫秒时间戳")
        # 为已采用文本时间的旧库补充调用时的 SDK 编号。旧版只有 DeepSeek 会写日志。
        # 在同一离线事务中更新列、索引和字段说明，服务启动与 Worker 都不改表。
        fields = {row[1] for row in db.execute("PRAGMA table_info(workflow_agent_turns)")}
        if "turn_id" in fields and "sdk_session_id" not in fields:
            upgrade = """
            ALTER TABLE workflow_agent_turns ADD COLUMN sdk_session_id TEXT
                CHECK (sdk_session_id IS NULL OR length(trim(sdk_session_id)) > 0);
            UPDATE workflow_agent_turns SET sdk_session_id=(
                SELECT external_session_id FROM workflow_runs WHERE run_id=workflow_agent_turns.run_id
            );
            """
            schema = schema.replace("BEGIN IMMEDIATE;", "BEGIN IMMEDIATE;" + upgrade, 1)
        db.executescript(schema)
        # 已有表不会被 CREATE TABLE IF NOT EXISTS 改写。离线确认关键字段存在即可。
        db.execute("SELECT harness_profile, external_session_id FROM workflow_runs LIMIT 0")
        db.execute("SELECT turn_id FROM workflow_agent_turns LIMIT 0")
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("数据库完整性检查失败，请核查数据库")
    print("已完成离线建表与完整性检查", target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="指定独立练习库，默认读取 workflow.database")
    args = parser.parse_args()
    initialize(args.database or database_path())
