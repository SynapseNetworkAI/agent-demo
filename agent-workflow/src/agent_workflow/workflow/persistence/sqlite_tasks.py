"""任务看板实际需要的 SQLite 读写。负责提交、查询和有凭据的人工重试，领取由 Worker 负责。"""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterator
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import TypeAdapter

from ...database import open_database
from ...db_time import TIME_COLUMNS, db_time, unix_ms
from ..domain.entities import (
    AgentAttempt,
    Approval,
    AttemptErrorCode,
    AttemptStatus,
    Candidate,
    CheckResult,
    Decision,
    DeliveryOperation,
    DeliveryStatus,
    Granularity,
    OutboxEvent,
    StepKind,
    StepPurpose,
    StepStatus,
    TaskSpec,
    TurnReference,
    Verdict,
    VerificationReport,
    WorkflowRun,
    WorkflowStep,
)
from ..domain.errors import WorkflowDataError
from ..domain.recovery import RetryEvidence, manual_retry_allowed
from ..domain.state import WorkflowEvent, WorkflowState, transition
from ..domain.store import RunSnapshot
from ..domain.verification import reverify_allowed
from .completion import enqueue


class SubmissionConflict(Exception):
    """同一用户重复使用一个请求编号，却提交了另一份任务内容。"""


class RetryConflict(Exception):
    """前端版本过期、幂等键复用或缺少安全的重试依据。"""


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


def _report(row: sqlite3.Row) -> VerificationReport:
    fields = _fields(row)
    fields["checks"] = _checks.validate_json(fields.pop("checks_json"))
    fields["verdict"] = Verdict(fields["verdict"])
    return VerificationReport(**fields)


def _step(row: sqlite3.Row) -> WorkflowStep:
    """候选查询和详情共用一个转换入口。dataclass 不会把数据库字符串自动转成枚举。"""
    data = _fields(row)
    data["kind"] = StepKind(data["kind"])
    data["status"] = StepStatus(data["status"])
    if data["purpose"]:
        data["purpose"] = StepPurpose(data["purpose"])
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

    @staticmethod
    def _latest(db: sqlite3.Connection, run_id: int, step_id: str) -> AgentAttempt | None:
        """复用调用方的连接。latest 用只读快照，begin 在写锁内重读同一步的最新记录。"""
        # 同一步可能在一秒内登记多次。按实际登记序号排序，不能过滤掉未完成或其他配置的记录。
        row = db.execute("""
            SELECT * FROM workflow_agent_turns
            WHERE run_id = ? AND step_id = ?
            ORDER BY attempt_no DESC
            LIMIT 1
        """, (run_id, step_id)).fetchone()

        # 只有未查到记录才返回 None。已登记但没有回执时，turn_id 也可能为空。
        if row is None:
            return None

        # _fields 按列名生成字典，把时间文本转为 Unix 毫秒，并保留数据库中的 NULL。
        # dataclass 不会根据类型注解自动转换枚举和布尔值，需在存储层还原。
        data = _fields(row)
        data["status"] = AttemptStatus(data["status"])
        if data["error_code"] is not None:
            data["error_code"] = AttemptErrorCode(data["error_code"])
        data["retryable"] = bool(data["retryable"])
        if data["usage_granularity"] is not None:
            data["usage_granularity"] = Granularity(data["usage_granularity"])
        return AgentAttempt(**data)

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
            # 每个新任务都从开发开始。执行用途由工作流决定，不能从仓库名称推断。
            db.execute("""
                INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at, purpose)
                VALUES (?, 'execute-1', ?, ?, ?, ?)
            """, (run.run_id, StepKind.EXECUTE, timestamp, timestamp, StepPurpose.DEVELOP))
            db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, request_id, detail, created_at)
                VALUES (?, ?, 1, 'SUBMITTED', ?, ?, '任务已提交，等待执行', ?)
            """, (str(uuid4()), run.run_id, run.version, request_id, timestamp))
            return run

    def list_runs(self, *, submitted_by: str, status: WorkflowState | None,
                  q: str | None, limit: int, offset: int) -> tuple[WorkflowRun, ...]:
        cards = self.list_cards(submitted_by=submitted_by, status=status, q=q, limit=limit, offset=offset)
        return tuple(run for run, _ in cards)

    def list_cards(self, *, submitted_by: str, status: WorkflowState | None,
                   q: str | None, limit: int, offset: int) -> tuple[tuple[WorkflowRun, WorkflowStep | None], ...]:
        """按页同时读出末步，避免每张卡片单独查一次详情。时间精度为秒，同秒由 rowid 决定顺序。"""
        with self._transaction() as db:
            rows = db.execute("""
                SELECT * FROM workflow_runs WHERE submitted_by=:actor
                  AND (:status IS NULL OR status=:status)
                  AND instr(lower(title), lower(:q)) > 0
                ORDER BY updated_at DESC, run_id DESC LIMIT :limit OFFSET :offset
            """, {"actor": submitted_by, "status": status, "q": (q or "").strip(),
                  "limit": limit, "offset": offset})
            runs = tuple(_run(row) for row in rows)
            if not runs:
                return ()
            ids = tuple(run.run_id for run in runs)
            steps = db.execute(f"""
                SELECT * FROM workflow_steps WHERE rowid IN (
                    SELECT (SELECT s.rowid FROM workflow_steps s WHERE s.run_id=r.run_id
                            ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1)
                    FROM workflow_runs r WHERE r.run_id IN ({",".join("?" for _ in ids)})
                )
            """, ids)
            last = {row["run_id"]: _step(row) for row in steps}
            return tuple((run, last.get(run.run_id)) for run in runs)

    def get(self, run_id: int) -> RunSnapshot | None:
        """只读当前候选的证据，避免修复后旧报告出现在新版本的详情中。"""
        with self._transaction() as db:
            return self._snapshot(db, run_id)

    def _snapshot(self, db: sqlite3.Connection, run_id: int) -> RunSnapshot | None:
        """重试的事务内复查与只读详情使用同一连接上的同一套查询。"""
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
            # 交付时精确读取授权所引用的 PASS 报告，避免后续复测改变依据。
            report_id = approval.report_id if approval else None
            checked = db.execute("""
                SELECT * FROM workflow_reports WHERE run_id=? AND candidate_sha=?
                  AND (? IS NULL OR report_id=?)
                ORDER BY created_at DESC, rowid DESC LIMIT 1
            """, (*key, report_id, report_id)).fetchone()
            if checked:
                report = _report(checked)
            delivery = db.execute("""
                SELECT * FROM workflow_operations WHERE run_id=? AND candidate_sha=?
            """, key).fetchone()
            if delivery:
                operation = DeliveryOperation(**(_fields(delivery) | {
                    "status": DeliveryStatus(delivery["status"]),
                }))
        failed = None
        if steps and steps[-1].status is StepStatus.FAILED:
            failed = self._latest(db, run_id, steps[-1].step_id)
        return RunSnapshot(run=run, steps=steps, candidate=candidate, report=report,
                           approval=approval, operation=operation, last_seq=last_seq, failed_attempt=failed)

    def previous_reports(self, report: VerificationReport, *, actor: str) -> tuple[VerificationReport, ...]:
        """仅详情页读取当前提交上更早的报告。即使并发产生了新报告，也不混入这次快照。"""
        with self._transaction() as db:
            rows = db.execute("""
                SELECT p.* FROM workflow_reports p
                JOIN workflow_runs r ON r.run_id=p.run_id
                JOIN workflow_reports active ON active.report_id=? AND active.run_id=p.run_id
                     AND active.candidate_sha=p.candidate_sha
                WHERE p.run_id=? AND p.candidate_sha=? AND r.submitted_by=?
                  AND (p.created_at,p.rowid)<(active.created_at,active.rowid)
                ORDER BY p.created_at DESC,p.rowid DESC LIMIT 5
            """, (report.report_id, report.run_id, report.candidate_sha, actor))
            return tuple(_report(row) for row in rows)

    def reverify(self, run_id: int, *, actor: str, request_id: str, expected_version: int,
                 candidate_sha: str, report_id: str, now: int) -> int:
        """重新排队独立验收，原报告、候选、尝试记录、修复预算全部保留。

        在同一个 BEGIN IMMEDIATE 事务中复核权限、递增版本、新建 VERIFY 和写事件。
        同一请求重放时即使已进入交付也只返回原版本。不同请求竞争时只有一方能更新。
        """
        event = WorkflowEvent.REVERIFY
        # 事件 ID 绑定完整请求，避免同一个请求号换成另一个 SHA 或旧报告后命中原回执。
        event_id = str(uuid5(NAMESPACE_URL,
                             f"reverify/{run_id}/{request_id}/{expected_version}/{candidate_sha}/{report_id}"))
        with self._transaction(write=True) as db:
            snapshot = self._snapshot(db, run_id)
            if snapshot is None or snapshot.run.submitted_by != actor:
                raise RetryConflict("任务不可用，请刷新详情")
            prior = db.execute("""SELECT event_id, run_version FROM workflow_outbox
                                  WHERE run_id=? AND event_type=? AND request_id=?""",
                               (run_id, event, request_id)).fetchone()
            if prior:
                if prior["event_id"] != event_id:
                    raise RetryConflict("请求编号已用于其他重验内容")
                return prior["run_version"]
            run = snapshot.run
            if (run.version != expected_version or run.candidate_sha != candidate_sha
                    or not snapshot.report or snapshot.report.report_id != report_id
                    or not reverify_allowed(snapshot)):
                raise RetryConflict("当前候选、验收报告或任务状态已变化，请重新核对")
            target = transition(run.status, event, retries_left=run.retries_left)
            timestamp = db_time(now)
            updated = db.execute("""UPDATE workflow_runs SET status=?, version=version+1, updated_at=?
                                    WHERE run_id=? AND version=? AND candidate_sha=? AND status=?""",
                                 (target, timestamp, run_id, expected_version, candidate_sha, run.status))
            if updated.rowcount != 1:
                raise RetryConflict("任务已变化，无法重验")
            enqueue(db, run_id, StepKind.VERIFY, timestamp)
            db.execute("""INSERT INTO workflow_outbox
                       (event_id,run_id,seq,event_type,run_version,request_id,detail,created_at)
                       VALUES (?,?,?,?,?,?,?,?)""",
                       (event_id, run_id, snapshot.last_seq + 1, event, expected_version + 1,
                        request_id, f"原候选 {candidate_sha} 已重新排队验收", timestamp))
            return expected_version + 1

    def find_turn(self, run_id: int, turn_id: str, *, actor: str) -> TurnReference | None:
        """一次查询同时核对任务归属、步骤和回执，避免用别人的 turn_id 读取会话。

        开发、写测试和修复可能各自创建 SDK 会话，不能用工单上最新的 external_session_id。
        只允许读取已被步骤采纳的结果。接管时日志保留原 epoch，另记 adopted_epoch。
        """
        with self._transaction() as db:
            row = db.execute("""
                SELECT r.session_id, t.step_id, t.epoch, t.turn_id, t.harness_profile,
                       t.sdk_session_id, t.external_turn
                FROM workflow_runs r
                JOIN workflow_steps s ON s.run_id = r.run_id
                JOIN workflow_agent_turns t ON t.run_id = s.run_id AND t.step_id = s.step_id
                     AND t.turn_id = s.turn_id AND coalesce(t.adopted_epoch, t.epoch) = s.epoch
                WHERE r.run_id = ? AND r.submitted_by = ? AND s.turn_id = ?
                  AND s.kind = 'EXECUTE' AND s.status IN ('SUCCEEDED', 'FAILED')
                  AND t.status = 'COMPLETED' AND t.harness_profile = r.harness_profile
                  AND t.sdk_session_id IS NOT NULL
            """, (run_id, actor, turn_id)).fetchone()
        return TurnReference(**row) if row else None

    def events(self, run_id: int, *, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """只读取时间线，不投递、不标记已消费。"""
        with self._transaction() as db:
            return tuple(OutboxEvent(**_fields(row)) for row in db.execute("""
                SELECT * FROM workflow_outbox WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?
            """, (run_id, after_seq, limit)))

    def retry(self, run_id: int, *, actor: str, request_id: str, expected_version: int,
              now: int, evidence: RetryEvidence | None = None) -> int:
        """原子地批准一次重试，返回该命令产生的版本。不会在 HTTP 请求里调用 Agent。

        旧 SDK 的证据在事务外读取。进入写锁后重新读取身份、版本、步骤和尝试，
        再次核实证据仍属于同一条记录。授权、清理步骤错误、更新版本和事件一起提交。
        """
        event = WorkflowEvent.MANUAL_RETRY
        with self._transaction(write=True) as db:
            snapshot = self._snapshot(db, run_id)
            if not snapshot or snapshot.run.submitted_by != actor:
                raise RetryConflict("任务已变更，请刷新后重试")
            # 同一次操作的 HTTP 回执可能丢失。即使 Worker 已领取，也要返回第一次的
            # 回执版本。请求只包含版本和请求号，旧版本 + 1 唯一确定这次操作的结果。
            prior = db.execute("""
                SELECT run_version FROM workflow_outbox
                WHERE run_id=? AND event_type=? AND request_id=?
            """, (run_id, event, request_id)).fetchone()
            if prior:
                if prior["run_version"] != expected_version + 1:
                    raise RetryConflict("请求编号已用于其他版本")
                return prior["run_version"]

            run, last = snapshot.run, snapshot.failed_attempt
            if run.version != expected_version:
                raise RetryConflict("任务已更新，请重新核对失败记录")
            if not manual_retry_allowed(snapshot, evidence):
                raise RetryConflict("当前步骤不能安全重试或已达到尝试上限")
            # 重排目标是原步骤。Git 准备失败时，这一代还没有任何模型调用记录。
            current = snapshot.steps[-1]
            state = transition(run.status, event, retries_left=run.retries_left)
            timestamp = db_time(now)
            failure = None
            if last is not None and last.epoch == current.epoch:
                # 只有本代确实登记过 SDK 调用才需要修改 retryable。上一代已放行的记录保持原样。
                if last.status is AttemptStatus.UNKNOWN and evidence:
                    failure = evidence.failure
                    failure.validate()
                granted = db.execute("""
                    UPDATE workflow_agent_turns SET status='FAILED', retryable=1, error_code=?, error_message=?
                    WHERE invocation_id=? AND status=? AND retryable=0
                """, (failure.error_code if failure else last.error_code,
                      failure.error_message if failure else last.error_message, last.invocation_id, last.status))
                if granted.rowcount != 1:
                    raise RetryConflict("执行凭据已变化，请刷新任务")

            # 两种失败共用同一个入队事务。这里不领取、不调用模型，下一次 claim 才递增 epoch。
            step = db.execute("""
                UPDATE workflow_steps SET status='PENDING', error=NULL, next_retry_at=NULL, updated_at=?
                WHERE run_id=? AND step_id=? AND epoch=? AND status='FAILED'
            """, (timestamp, run_id, current.step_id, current.epoch))
            updated = db.execute("""
                UPDATE workflow_runs SET status=?, version=version+1, updated_at=?
                WHERE run_id=? AND submitted_by=? AND version=?
            """, (state, timestamp, run_id, actor, expected_version))
            if step.rowcount != 1 or updated.rowcount != 1:
                raise RetryConflict("重试条件已变化，请刷新任务")
            detail = f"手动重试已提交，步骤 {current.step_id} 等待领取"
            if failure:
                detail = f"已核实首次请求被拒绝。{failure.error_message}。{detail}"
            recorded = db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, request_id, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (str(uuid4()), run_id, snapshot.last_seq + 1, event, expected_version + 1,
                  request_id, detail, timestamp))
            if recorded.rowcount != 1:
                raise WorkflowDataError("未能记录重试事件，已撤销本次重排")
            return expected_version + 1
