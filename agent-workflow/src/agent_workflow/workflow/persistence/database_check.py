"""Worker 启动前核实任务库。只做诊断，建表和数据变更仍由离线脚本负责。"""

import shlex
import sqlite3
from contextlib import closing
from dataclasses import fields
from pathlib import Path

from agent_harness_sdk.metering import ModelUsage

from ...database import open_database
from ...db_time import TIME_COLUMNS
from ..domain.entities import (
    AgentAttempt,
    Approval,
    Candidate,
    DeliveryOperation,
    OutboxEvent,
    VerificationReport,
    WorkflowRun,
    WorkflowStep,
)
from ..domain.errors import DatabaseCheckError

# 复用仓储读取时构造的实体，避免维护两份同样的字段清单。表名是程序常量。
_TABLES = {
    "workflow_runs": WorkflowRun,
    "workflow_steps": WorkflowStep,
    "workflow_agent_turns": AgentAttempt,
    "workflow_model_calls": ModelUsage,
    "workflow_candidates": Candidate,
    "workflow_reports": VerificationReport,
    "workflow_approvals": Approval,
    "workflow_operations": DeliveryOperation,
    "workflow_outbox": OutboxEvent,
}


def _schema_problems(db: sqlite3.Connection) -> list[str]:
    """只读取 SQLite 元数据。一次列出所有缺失字段，避免每修好一列才发现下一处错误。"""
    problems = []
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, entity in _TABLES.items():
        if table not in tables:
            problems.append(f"缺表 {table}")
            continue

        expected = {field.name for field in fields(entity)}
        if entity is ModelUsage:
            # Charge 在表中展开为价格版本、币种和整数金额。
            expected.remove("charge")
            expected.update({"id", "invocation_id", "granularity", "price_version", "currency", "cost_amount"})
            links = {(row["table"], row["from"], row["to"])
                     for row in db.execute("PRAGMA foreign_key_list(workflow_model_calls)")}
            if not {("workflow_agent_turns", "invocation_id", "invocation_id"),
                    ("workflow_agent_turns", "granularity", "usage_granularity")} <= links:
                problems.append("workflow_model_calls 应直接关联执行尝试与计量粒度")
        elif entity is WorkflowStep:
            # 一个毫秒截止时间在库里拆成整秒文本和三位毫秒尾数。
            expected.add("lease_fraction")
        elif entity is VerificationReport:
            # 报告中的 checks 元组在数据库中存为一列 JSON 文本。
            expected.remove("checks")
            expected.add("checks_json")

        columns = db.execute(f'PRAGMA table_info("{table}")').fetchall()
        types = {row["name"]: row["type"].upper() for row in columns}
        for name in sorted(expected - types.keys()):
            problems.append(f"缺列 {table}.{name}")
        for name in sorted(TIME_COLUMNS & types.keys()):
            if types[name] != "TEXT":
                problems.append(f"{table}.{name} 应为 TEXT")

        # 旧库即使手动补了新列，旧主键仍可能阻止同一步登记第二次尝试。
        if entity is AgentAttempt:
            index = db.execute("PRAGMA index_list(workflow_agent_turns)")
            if not any(r["name"] == "workflow_usage_scope" and r["unique"] and not r["partial"] for r in index):
                problems.append("缺少用量归属唯一索引 workflow_usage_scope")
            key_fields = sorted((row for row in columns if row["pk"]), key=lambda row: row["pk"])
            primary_key = tuple(row["name"] for row in key_fields)
            if primary_key != ("run_id", "step_id", "epoch"):
                problems.append(f"{table} 主键应为 (run_id, step_id, epoch)")

    # 这两个唯一索引分别约束跨任务会话绑定、同一步的未决或最终尝试。
    for table, index in (("workflow_runs", "workflow_sdk_session"),
                         ("workflow_agent_turns", "workflow_one_unresolved_or_final")):
        if table in tables:
            indexes = db.execute(f'PRAGMA index_list("{table}")')
            if not any(row["name"] == index and row["unique"] and row["partial"] for row in indexes):
                problems.append(f"缺少部分唯一索引 {index}")
    return problems


def check_worker_database(path: Path) -> None:
    """启动时检查实际任务库。出错保留异常链，命令入口只输出可安全展示的诊断。"""
    # --database 可能覆盖默认配置。诊断命令也必须指向这个文件，避免误操作另一个库。
    offline = ("请核对库路径，并在 agent-workflow 目录离线运行 "
               f"../.venv/bin/python infra/init_db.py --database {shlex.quote(str(path))}")
    try:
        # 复用 mode=rw，路径填错时不能静默创建空文件。任何异常都会关闭本次专用连接。
        with closing(open_database(path)) as db:
            db.row_factory = sqlite3.Row
            # 先在同一读快照中核验表结构，再检查文件和外键。健康的旧库也能通过
            # quick_check，但不一定支持 next_retry_at 等当前队列查询所需的字段。
            db.execute("BEGIN")
            problems = _schema_problems(db)
            if problems:
                raise DatabaseCheckError(f"工作流数据库结构不匹配 | {path} | {'，'.join(problems)}。{offline}")
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise DatabaseCheckError(f"工作流数据库完整性检查失败 | {path} | 请先核实文件或备份")
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise DatabaseCheckError(f"工作流数据库外键检查失败 | {path} | 请离线检查关联数据")
            db.rollback()

            # 能查询不等于能领取。独立申请写事务并立即释放，不执行任何业务写入。
            # 这样完整性扫描期间不会一直占用写锁，后续 claim 仍须自行复核执行权。
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
    except FileNotFoundError as exc:
        raise DatabaseCheckError(f"工作流数据库文件不存在 | {path} | {offline}") from exc
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        reason = {
            sqlite3.SQLITE_BUSY: "数据库正忙，请等待其他事务结束后重试",
            sqlite3.SQLITE_LOCKED: "数据库被锁定，请检查未结束的事务",
            sqlite3.SQLITE_READONLY: "数据库只读，请检查文件和目录的写权限",
            sqlite3.SQLITE_CANTOPEN: "无法打开数据库，请检查路径和权限",
            sqlite3.SQLITE_NOTADB: "文件不是有效的 SQLite 数据库，请检查路径",
            sqlite3.SQLITE_CORRUPT: "数据库损坏，请先核实备份",
        }.get(code, "请离线检查文件、表结构和访问权限")
        name = getattr(exc, "sqlite_errorname", type(exc).__name__)
        raise DatabaseCheckError(f"工作流数据库检查失败 | {path} | {name}，{reason}") from exc
