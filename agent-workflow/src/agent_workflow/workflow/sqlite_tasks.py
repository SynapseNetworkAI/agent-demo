"""任务看板实际需要的 SQLite 读写。这里只登记待执行步骤，不领取、不迁移状态。"""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from pydantic import TypeAdapter

from ..database import open_database
from ..db_time import TIME_COLUMNS, db_time, unix_ms
from .entities import (
    Approval, Candidate, CheckResult, Decision, DeliveryOperation, DeliveryStatus,
    OutboxEvent, StepKind, StepStatus, TaskSpec, VerificationReport, Verdict, WorkflowRun,
    WorkflowStep,
)
from .state import WorkflowState
from .store import RunSnapshot


class SubmissionConflict(Exception):
    """同一用户重复使用一个请求编号，却提交了另一份任务内容。"""


# 数据库存储的是 JSON 数组。只在读写边界转换一次，业务层拿到有类型的检查项。
_checks = TypeAdapter(tuple[CheckResult, ...])


def _fields(row: sqlite3.Row) -> dict[str, Any]:
    """读出业务行时恢复时间类型。普通字段和 NULL 保持原值。"""
    data = dict(row)
    for name in TIME_COLUMNS.intersection(data):
        if data[name] is not None:
            data[name] = unix_ms(data[name])
    # 毫秒尾数只属于数据库的存储格式，传给 WorkflowStep 的仍是一个完整截止时间。
    if "lease_fraction" in data:
        fraction = data.pop("lease_fraction")
        if data["lease_until"] is not None:
            data["lease_until"] += int(fraction)
    return data


def _run(row: sqlite3.Row) -> WorkflowRun:
    return WorkflowRun(**(_fields(row) | {"status": WorkflowState(row["status"])}))


def _step(row: sqlite3.Row) -> WorkflowStep:
    """候选查询和详情共用一个转换入口。dataclass 不会把数据库字符串自动转成枚举。"""
    data = _fields(row)
    data["kind"] = StepKind(data["kind"])
    data["status"] = StepStatus(data["status"])
    return WorkflowStep(**data)


class SQLiteTaskStore:
    """实现 WorkflowStore 的任务登记和读取部分。实例只保存路径，不在线程间共用连接。"""

    def __init__(self, path: Path, *, profile: str = "local_v1") -> None:
        self.path = path
        self.profile = profile  # 旧任务按库中原值恢复，只有新建时使用此默认值。

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        # 每次请求独立连接。读事务保证卡片和验收记录来自同一快照。
        # 写事务先取得写锁，再判断请求是否已处理，避免并发请求重复创建任务。
        with closing(open_database(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def create(self, spec: TaskSpec, *, submitted_by: str, request_id: str,
               now: int) -> WorkflowRun:
        """登记任务时使用数据库的 PENDING 和版本默认值。任一 INSERT 失败整批回滚。"""
        with self._transaction(write=True) as db:
            existing = db.execute(
                "SELECT * FROM workflow_runs WHERE submitted_by=? AND request_id=?",
                (submitted_by, request_id),
            ).fetchone()
            fields = asdict(spec)
            if existing is not None:
                if any(existing[key] != value for key, value in fields.items()):
                    raise SubmissionConflict
                return _run(existing)

            # 只分配关联编号。SDK 首次保存对话时才在自己的存储中建立会话。
            session_id = str(uuid4())
            timestamp = db_time(now)
            row = db.execute("""
                INSERT INTO workflow_runs
                    (session_id, harness_profile, submitted_by, request_id, title, criteria, kind, priority,
                     agent, repository, target_branch, created_at, updated_at)
                VALUES (:session_id, :profile, :actor, :request_id, :title, :criteria, :kind, :priority,
                        :agent, :repository, :target_branch, :now, :now)
                RETURNING *
            """, fields | {"session_id": session_id, "profile": self.profile, "actor": submitted_by,
                           "request_id": request_id, "now": timestamp}).fetchone()
            run = _run(row)
            # 这里只创建工作清单。turn_id 由将来真正执行 engine.run 时产生。
            db.execute("""
                INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at)
                VALUES (?, 'execute-1', ?, ?, ?)
            """, (run.run_id, StepKind.EXECUTE, timestamp, timestamp))
            db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, request_id, detail, created_at)
                VALUES (?, ?, 1, 'SUBMITTED', ?, ?, '任务已提交，等待执行', ?)
            """, (str(uuid4()), run.run_id, run.version, request_id, timestamp))
            return run

    def list_runs(self, *, submitted_by: str, status: WorkflowState | None,
                  q: str | None, limit: int, offset: int) -> tuple[WorkflowRun, ...]:
        """同一秒内用 run_id 打破排序并列。instr 按字面匹配标题，不解释通配符。"""
        with self._transaction() as db:
            rows = db.execute("""
                SELECT * FROM workflow_runs WHERE submitted_by=:actor
                  AND (:status IS NULL OR status=:status)
                  AND instr(lower(title), lower(:q)) > 0
                ORDER BY updated_at DESC, run_id DESC LIMIT :limit OFFSET :offset
            """, {"actor": submitted_by, "status": status, "q": (q or "").strip(),
                  "limit": limit, "offset": offset})
            return tuple(_run(row) for row in rows)

    def get(self, run_id: int) -> RunSnapshot | None:
        """只读当前候选的证据，避免修复后旧报告出现在新版本的详情中。"""
        with self._transaction() as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return None
            run = _run(row)
            steps = tuple(
                _step(step)
                for step in db.execute(
                    "SELECT * FROM workflow_steps WHERE run_id=? ORDER BY created_at, rowid",
                    (run_id,),
                )
            )
            last_seq = db.execute(
                "SELECT coalesce(max(seq), 0) FROM workflow_outbox WHERE run_id=?", (run_id,),
            ).fetchone()[0]
            candidate = report = approval = operation = None
            if run.candidate_sha:
                key = (run_id, run.candidate_sha)
                candidate = Candidate(**_fields(db.execute("""
                    SELECT * FROM workflow_candidates WHERE run_id=? AND candidate_sha=?
                """, key).fetchone()))
                approved = db.execute("""
                    SELECT * FROM workflow_approvals WHERE run_id=? AND candidate_sha=?
                """, key).fetchone()
                if approved:
                    approval = Approval(**(_fields(approved) | {"decision": Decision(approved["decision"])}))
                # 有人工决定时精确读取当时的报告，避免后来复测覆盖审批依据。
                report_id = approval.report_id if approval else None
                checked = db.execute("""
                    SELECT * FROM workflow_reports WHERE run_id=? AND candidate_sha=?
                      AND (? IS NULL OR report_id=?)
                    ORDER BY created_at DESC, rowid DESC LIMIT 1
                """, (*key, report_id, report_id)).fetchone()
                if checked:
                    fields = _fields(checked)
                    fields["checks"] = _checks.validate_json(fields.pop("checks_json"))
                    fields["verdict"] = Verdict(fields["verdict"])
                    report = VerificationReport(**fields)
                delivery = db.execute("""
                    SELECT * FROM workflow_operations WHERE run_id=? AND candidate_sha=?
                """, key).fetchone()
                if delivery:
                    operation = DeliveryOperation(**(_fields(delivery) | {
                        "status": DeliveryStatus(delivery["status"]),
                    }))
            return RunSnapshot(run=run, steps=steps, candidate=candidate, report=report,
                               approval=approval, operation=operation, last_seq=last_seq)

    def events(self, run_id: int, *, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """只读取时间线，不投递、不标记已消费。"""
        with self._transaction() as db:
            return tuple(OutboxEvent(**_fields(row)) for row in db.execute("""
                SELECT * FROM workflow_outbox WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?
            """, (run_id, after_seq, limit)))
