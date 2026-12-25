"""外部 SDK 的执行记录。SDK 在事务外运行，单条记录只能从 STARTED 到 COMPLETED。"""

import sqlite3
from collections.abc import Callable
from uuid import uuid4

from ..db_time import db_time, lease_parts
from .entities import WorkflowRun, WorkflowStep
from .runner import ExecutionInterrupted
from .sqlite_tasks import SQLiteTaskStore


class ExecutionConflict(ExecutionInterrupted):
    """失租、重复调用或会话不匹配。调用方必须先核对，不能切换提供方重试。"""


class ExecutionJournal(SQLiteTaskStore):
    """复用任务仓储的连接和短事务。传入领取后的快照，不接受浏览器声明的 owner。"""

    def _check(self, db: sqlite3.Connection, run: WorkflowRun, step: WorkflowStep, now: int) -> None:
        # 这几个值来自 _claim_one 已比对过的同一张票据。必须在拿到写锁之后再读时间。
        # 不能只判断 owner，进程重启仍可能使用同名 Worker，但 epoch 已经改变。
        row = db.execute("""
            SELECT 1 FROM workflow_runs r JOIN workflow_steps s ON r.run_id=s.run_id
            WHERE r.run_id=? AND r.session_id=? AND r.version=? AND r.harness_profile=?
              AND r.status='EXECUTING' AND s.step_id=? AND s.kind='EXECUTE'
              AND s.status='RUNNING' AND s.owner=? AND s.epoch=?
              AND (s.lease_until, s.lease_fraction) > (?, ?)
        """, (run.run_id, run.session_id, run.version, self.profile,
              step.step_id, step.owner, step.epoch, *lease_parts(now))).fetchone()
        if not row or step.run_id != run.run_id or run.harness_profile != self.profile:
            raise ExecutionConflict("执行权已失效或任务不属于此配置")

    def begin(self, run: WorkflowRun, step: WorkflowStep, session_id: str,
              prompt: str, clock: Callable[[], int]) -> str:
        """发出输入前原子绑定外部会话和本地轮次。提交后进程崩溃也不会自动重放。"""
        if not session_id.strip() or run.external_session_id not in (None, session_id):
            raise ExecutionConflict("外部会话与原绑定不一致")
        turn_id = str(uuid4())
        with self._transaction(write=True) as db:
            now = clock()
            self._check(db, run, step, now)
            # 这是执行元数据，不推进状态机版本。只允许从空绑定到首个会话或匹配已有会话。
            changed = db.execute("""
                UPDATE workflow_runs SET external_session_id=?
                WHERE run_id=? AND external_session_id IS ?
            """, (session_id, run.run_id, run.external_session_id))
            if changed.rowcount != 1:
                raise ExecutionConflict("外部会话已被其他执行者绑定")
            inserted = db.execute("""
                INSERT INTO workflow_agent_turns
                (run_id, step_id, turn_id, epoch, status, prompt_chars, started_at)
                VALUES (?, ?, ?, ?, 'STARTED', ?, ?)
                ON CONFLICT(run_id, step_id) DO NOTHING
            """, (run.run_id, step.step_id, turn_id, step.epoch, len(prompt), db_time(now)))
            if inserted.rowcount != 1:
                raise ExecutionConflict("此步骤已有执行记录，先核对结果，禁止重复发送")
        return turn_id

    def check_before_input(self, run: WorkflowRun, step: WorkflowStep, clock: Callable[[], int]) -> None:
        """首次权限设置也可能阻塞，发出实际任务前再次确认执行权。检查期间不持有外部调用。"""
        with self._transaction() as db:
            self._check(db, run, step, clock())

    def complete(self, run: WorkflowRun, step: WorkflowStep, turn_id: str,
                 external_turn: int | None, answer: str, clock: Callable[[], int]) -> None:
        """只确认 SDK 的执行事实。状态迁移仍属于 Worker.finish，不能在这里宣告验收通过。"""
        with self._transaction(write=True) as db:
            now = clock()
            self._check(db, run, step, now)
            updated = db.execute("""
                UPDATE workflow_agent_turns
                SET status='COMPLETED', external_turn=?, answer_chars=?, completed_at=?
                WHERE run_id=? AND step_id=? AND turn_id=? AND epoch=? AND status='STARTED'
            """, (external_turn, len(answer), db_time(now), run.run_id, step.step_id, turn_id, step.epoch))
            if updated.rowcount != 1:
                raise ExecutionConflict("执行记录缺失或已经确认")
