"""两类 SDK 共用执行凭据。两段短事务之间运行 Agent，不持有 SQLite 写锁。"""

import sqlite3
from collections.abc import Callable
from uuid import uuid4

from ..db_time import db_time, lease_parts
from .entities import WorkflowRun, WorkflowStep
from .runner import ExecutionInterrupted
from .sqlite_tasks import SQLiteTaskStore


class ExecutionConflict(ExecutionInterrupted):
    """失租、重复调用或会话不匹配。先核对现场，禁止自动重发。"""


class ExecutionJournal(SQLiteTaskStore):
    """STARTED 记录一次调用意图。只有核对成功返回的会话后才绑定并置为 COMPLETED。"""

    def _check(self, db: sqlite3.Connection, run: WorkflowRun, step: WorkflowStep, now: int) -> None:
        # 任务 ID、原绑定、版本、配置和有效租约必须同时匹配。IS 能正确比较两个 NULL。
        row = db.execute("""
            SELECT 1 FROM workflow_runs r JOIN workflow_steps s ON r.run_id=s.run_id
            WHERE r.run_id=? AND r.session_id=? AND r.version=? AND r.harness_profile=?
              AND r.external_session_id IS ?
              AND r.status='EXECUTING' AND s.step_id=? AND s.kind='EXECUTE'
              AND s.status='RUNNING' AND s.owner=? AND s.epoch=?
              AND (s.lease_until, s.lease_fraction) > (?, ?)
        """, (run.run_id, run.session_id, run.version, self.profile, run.external_session_id,
              step.step_id, step.owner, step.epoch, *lease_parts(now))).fetchone()
        if not row or step.run_id != run.run_id or run.harness_profile != self.profile:
            raise ExecutionConflict("执行权已失效、会话绑定或执行配置已改变")

    def begin(self, run: WorkflowRun, step: WorkflowStep, sdk_session_id: str,
              prompt: str, clock: Callable[[], int]) -> str:
        """发送任何输入前，登记句柄和调用编号。失败或中断时可据此排查，不能重放同一步。"""
        if (not sdk_session_id or not sdk_session_id.strip() or sdk_session_id == run.session_id
                or run.external_session_id not in (None, sdk_session_id)):
            raise ExecutionConflict("SDK 句柄与任务绑定不一致")
        invocation = str(uuid4())
        with self._transaction(write=True) as db:
            now = clock()
            self._check(db, run, step, now)
            # 不能让新任务接入其他任务的对话，包括另一任务尚未完成的首次调用。
            occupied = db.execute("""
                SELECT 1 FROM workflow_runs r WHERE r.harness_profile=? AND r.run_id<>?
                  AND (r.external_session_id=? OR EXISTS (
                      SELECT 1 FROM workflow_agent_turns t WHERE t.run_id=r.run_id AND t.sdk_session_id=?
                  )) LIMIT 1
            """, (self.profile, run.run_id, sdk_session_id, sdk_session_id)).fetchone()
            if occupied:
                raise ExecutionConflict("SDK 会话已被其他任务使用")
            inserted = db.execute("""
                INSERT INTO workflow_agent_turns
                (run_id, step_id, turn_id, epoch, status, prompt_chars, started_at, sdk_session_id)
                VALUES (?, ?, ?, ?, 'STARTED', ?, ?, ?)
                ON CONFLICT(run_id, step_id) DO NOTHING
            """, (run.run_id, step.step_id, invocation, step.epoch, len(prompt), db_time(now), sdk_session_id))
            if inserted.rowcount != 1:
                raise ExecutionConflict("此步骤已有执行记录，先核对结果，禁止重复发送")
        return invocation

    def check_before_input(self, run: WorkflowRun, step: WorkflowStep, clock: Callable[[], int]) -> None:
        """首次权限设置也可能阻塞，发出实际任务前再次确认执行权。"""
        with self._transaction() as db:
            self._check(db, run, step, clock())

    def complete(self, run: WorkflowRun, step: WorkflowStep, invocation: str, *,
                 session_id: str, answer: str, clock: Callable[[], int],
                 turn_id: str | None = None, external_turn: int | None = None) -> str:
        """只接收 SDK 成功结果。首次绑定与执行确认必须一起提交或回滚。

        自研 SDK 提供真实轮次 UUID。DeepSeek 的数字序号只在其会话内有效，
        所以工作流沿用调用编号作追踪键，另存 external_turn 供排查。
        """
        confirmed = invocation if turn_id is None else turn_id
        if not confirmed.strip() or not answer.strip():
            raise ExecutionConflict("轮次或最终回答为空")
        with self._transaction(write=True) as db:
            now = clock()
            self._check(db, run, step, now)
            # 结果 ID 须与发出输入前拿到的句柄一致。不能把 SDK 串线的回答写入本任务。
            updated = db.execute("""
                UPDATE workflow_agent_turns
                SET status='COMPLETED', turn_id=?, external_turn=?, answer_chars=?, completed_at=?
                WHERE run_id=? AND step_id=? AND turn_id=? AND epoch=? AND status='STARTED'
                  AND sdk_session_id=?
            """, (confirmed, external_turn, len(answer), db_time(now), run.run_id,
                  step.step_id, invocation, step.epoch, session_id))
            if updated.rowcount != 1:
                raise ExecutionConflict("SDK 会话不符、执行记录缺失或已经确认")
            if run.external_session_id is None:
                # 仅首次成功写入。此处不推进任务版本，状态变更由 finish 独立完成。
                bound = db.execute("""
                    UPDATE workflow_runs SET external_session_id=?
                    WHERE run_id=? AND external_session_id IS NULL
                """, (session_id, run.run_id))
                if bound.rowcount != 1:
                    raise ExecutionConflict("任务已经绑定其他 SDK 会话")
            elif run.external_session_id != session_id:
                raise ExecutionConflict("恢复后 SDK 返回了其他会话")
        return confirmed
