"""非模型步骤的事务提交。调用方已经锁定数据库并核实了最新票据，禁止在这里联网。"""
import json
import sqlite3
from dataclasses import asdict
from uuid import uuid4

from ..db_time import db_time
from .entities import DeliveryStatus, StepKind, StepPurpose, VerificationReport, Verdict
from .state import WorkflowEvent as Event, WorkflowState as State, transition
from .store import Lease, StepResult


def check_report(report: VerificationReport, run_id: int, sha: str) -> bool:
    """空报告、错版本或通过结论与逐项结果矛盾时，不能授权任何远端写入。"""
    if (report.run_id != run_id or report.candidate_sha != sha or not report.report_id.strip()
            or not report.evidence_ref.strip() or any(not c.label.strip() for c in report.checks)):
        return False
    if report.verdict is Verdict.INCONCLUSIVE:
        return True
    return bool(report.checks) and (report.verdict is Verdict.PASS) == all(c.passed for c in report.checks)


def enqueue(db: sqlite3.Connection, run_id: int, kind: StepKind, timestamp: str,
            purpose: StepPurpose | None = None) -> None:
    """保留历史步骤，新工作按类型分配独立序号。接管或技术重试不走这里。"""
    number = db.execute("SELECT COUNT(*) FROM workflow_steps WHERE run_id=? AND kind=?",
                        (run_id, kind)).fetchone()[0] + 1
    db.execute("""INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at, purpose)
                  VALUES (?, ?, ?, ?, ?, ?)""",
               (run_id, f"{kind.lower()}-{number}", kind, timestamp, timestamp, purpose))


def _verified(db: sqlite3.Connection, ticket: Lease, report: VerificationReport, timestamp: str) -> None:
    # 复用历史表的 PASS 复合外键，明确记录机器身份，无人工确认或额外审批步骤。
    operation_id = str(uuid4())
    db.execute("""INSERT INTO workflow_approvals
                  (run_id, candidate_sha, report_id, request_id, reviewer, decision, comment, created_at)
                  VALUES (?,?,?,?, 'system:verifier', 'APPROVE', '自动验收通过，仅允许创建草稿 PR', ?)""",
               (ticket.run_id, report.candidate_sha, report.report_id, operation_id, timestamp))
    db.execute("""INSERT INTO workflow_operations
                  (operation_id, run_id, candidate_sha, status, created_at, updated_at)
                  VALUES (?,?,?, 'PENDING', ?,?)""",
               (operation_id, ticket.run_id, report.candidate_sha, timestamp, timestamp))
    enqueue(db, ticket.run_id, StepKind.DELIVER, timestamp)


def finish_stage(db: sqlite3.Connection, ticket: Lease, row: sqlite3.Row, now: int,
                 result: StepResult) -> None:
    """验收、交付、核对共用相同的版本与步骤提交。业务修复次数和环境重试次数独立。"""
    rid, sha = ticket.run_id, row["candidate_sha"]
    kind, current = StepKind(row["kind"]), State(row["status"])
    timestamp, left = db_time(now), row["retries_left"]
    event, error = result.event, result.error
    retry_at = None
    if result.turn_id or result.candidate or not sha:
        raise ValueError("非执行步骤不能提交新候选或模型回执")
    if kind is StepKind.VERIFY:
        report = result.report
        if result.operation is not None:
            raise ValueError("验收不能直接写交付结果")
        if report is not None:
            if not check_report(report, rid, sha):
                raise ValueError("报告与当前候选或逐项检查不符")
            expected = {Verdict.PASS: Event.VERIFIED, Verdict.FAIL: Event.TEST_FAILED,
                        Verdict.INCONCLUSIVE: None}[report.verdict]
            if event is not expected:
                raise ValueError("验收事件与报告不一致")
            checks = json.dumps([asdict(c) for c in report.checks], ensure_ascii=False)
            db.execute("""INSERT INTO workflow_reports
                (report_id,run_id,candidate_sha,verdict,checks_json,evidence_ref,created_at)
                VALUES (?,?,?,?,?,?,?)""", (report.report_id, rid, sha, report.verdict, checks,
                                            report.evidence_ref, db_time(report.created_at)))
        if event is Event.VERIFIED and report and not error:
            _verified(db, ticket, report, timestamp)
            detail = "独立验收通过，已登记草稿 PR 交付"
        elif event is Event.TEST_FAILED and report:
            error = "验收未通过：" + "、".join(c.label for c in report.checks if not c.passed)[:350]
            detail = error
            if left:
                enqueue(db, rid, StepKind.EXECUTE, timestamp, StepPurpose.REPAIR)
                detail += "，已安排修复"
        elif event is None:
            error = error or "缺少可核实的验收证据"
            detail = error
            if report and ticket.epoch < row["max_attempts"]:
                retry_at = db_time(now + 5000 * ticket.epoch + 999)
            else:
                event = Event.STAGE_FAILED
        else:
            raise ValueError("验收缺少有效报告")
    else:
        saved = db.execute("SELECT * FROM workflow_operations WHERE run_id=? AND candidate_sha=?",
                           (rid, sha)).fetchone()
        op = result.operation
        if not saved or result.report or (op and (op.run_id, op.candidate_sha, op.operation_id)
                                           != (rid, sha, saved["operation_id"])):
            raise ValueError("交付结果与原操作不符")
        if event is Event.REMOTE_CONFIRMED:
            if (not op or op.status is not DeliveryStatus.CONFIRMED or op.remote_sha != sha
                    or not op.pr_number or not op.pr_url or saved["status"] not in ("SENDING", "UNKNOWN")):
                raise ValueError("不能确认未发送或版本不一致的 PR")
            db.execute("""UPDATE workflow_operations SET status='CONFIRMED', pr_number=?, pr_url=?,
                          remote_sha=?, updated_at=? WHERE operation_id=?""",
                       (op.pr_number, op.pr_url, sha, timestamp, op.operation_id))
            detail = f"已确认草稿 PR #{op.pr_number}，任务完成"
        elif event is Event.WRITE_UNCERTAIN and saved["status"] in ("SENDING", "UNKNOWN"):
            detail = error or "等待核对原 PR"
            db.execute("UPDATE workflow_operations SET status='UNKNOWN',updated_at=? WHERE operation_id=?",
                       (timestamp, saved["operation_id"]))
            if kind is StepKind.DELIVER:
                enqueue(db, rid, StepKind.RECONCILE, timestamp)
            elif ticket.epoch < row["max_attempts"]:
                retry_at = db_time(now + 5000 * ticket.epoch + 999)
            else:
                event = Event.RECONCILIATION_FAILED
                error = detail = "核对次数耗尽，请检查远端原 PR，禁止重复创建"
        elif event in (None, Event.STAGE_FAILED, Event.RECONCILIATION_FAILED):
            event = Event.STAGE_FAILED if kind is StepKind.DELIVER else Event.RECONCILIATION_FAILED
            error = detail = error or "交付失败，请检查远端"
            db.execute("UPDATE workflow_operations SET status='CONFLICT',updated_at=? WHERE operation_id=?",
                       (timestamp, saved["operation_id"]))
        else:
            raise ValueError("未授权的交付状态迁移")

    target = current if retry_at else transition(current, event, retries_left=left)
    repairing = event is Event.TEST_FAILED and left > 0
    if repairing:
        left -= 1
    # 修复从新目录和新会话开始。原 SDK 会话保存在对应的 workflow_agent_turns 行。
    status = "PENDING" if retry_at else ("FAILED" if target is State.BLOCKED else "SUCCEEDED")
    db.execute("""UPDATE workflow_steps SET status=?, error=?, updated_at=?, owner=NULL, lease_until=NULL,
                  lease_fraction='000', next_retry_at=? WHERE run_id=? AND step_id=?""",
               (status, error, timestamp, retry_at, rid, ticket.step_id))
    db.execute("""UPDATE workflow_runs SET status=?, retries_left=?, version=version+1, updated_at=?,
                  external_session_id=CASE WHEN ? THEN NULL ELSE external_session_id END WHERE run_id=?""",
               (target, left, timestamp, repairing, rid))
    db.execute("""INSERT INTO workflow_outbox(event_id,run_id,seq,event_type,run_version,detail,created_at)
                  SELECT ?,?,COALESCE(MAX(seq),0)+1,?,?,?,? FROM workflow_outbox WHERE run_id=?""",
               (str(uuid4()), rid, "RETRY_SCHEDULED" if retry_at else event.value,
                ticket.run_version+1, detail, timestamp, rid))
