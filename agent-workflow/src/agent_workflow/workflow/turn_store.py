"""两类 SDK 共用执行凭据。两段短事务之间运行 Agent，不持有 SQLite 写锁。"""

import sqlite3
from collections.abc import Callable
from uuid import uuid4

from ..db_time import db_time, lease_parts
from .entities import AgentAttempt, AttemptFailure, WorkflowRun, WorkflowStep
from .recovery import RetryPolicy
from .runner import ExecutionInterrupted
from .sqlite_tasks import SQLiteTaskStore
from .store import Lease


class ExecutionConflict(ExecutionInterrupted):
    """失租、重复调用或会话不匹配。先核对现场，禁止自动重发。"""


class ExecutionJournal(SQLiteTaskStore):
    """一次登记对应一行。第一次调用与成功确认已接通，后续练习见 docs/execution-journal.md。"""

    def latest(self, run_id: int, step_id: str) -> AgentAttempt | None:
        """练习 1。查询本步骤最后一次登记，没有记录时返回 None。

        按 run_id 和 step_id 同时过滤，再按 attempt_no 降序取一条。时间可能
        同秒，epoch 也可能跳号。把时间、枚举和 retryable 转成领域对象类型。
        这是供 Worker 决策的快照。写事务内复查时复用同一连接，不在锁内再调此方法。
        """
        raise NotImplementedError("练习 1：读取最近的执行尝试")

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
        """发送任何输入前登记调用意图，返回贯穿本次尝试的 invocation_id。"""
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
            # 练习 4。当前固定写入第 1 次，唯一约束继续阻止重发。先完成失败分流和
            # 冷却期领取，再在这个写事务内重读最新尝试与步骤上限，核对较新的 epoch、
            # 可重试的明确失败及剩余次数。通过后才分配下一个序号，不用 epoch 代替。
            inserted = db.execute("""
                INSERT INTO workflow_agent_turns
                (run_id, step_id, invocation_id, epoch, status, prompt_chars, started_at,
                 sdk_session_id, attempt_no, worker_id, harness_profile)
                VALUES (?, ?, ?, ?, 'STARTED', ?, ?, ?, 1, ?, ?)
                ON CONFLICT DO NOTHING
            """, (run.run_id, step.step_id, invocation, step.epoch, len(prompt),
                  db_time(now), sdk_session_id, step.owner, self.profile))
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

        练习 5。后续让调用方传入受控的 result_ref 和 finish_reason，和成功回执
        一起保存。旧数据没有可核实引用时不可自动采纳，不能从回答正文猜测提交。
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
                WHERE run_id=? AND step_id=? AND invocation_id=? AND epoch=? AND status='STARTED'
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

    def record_failure(self, ticket: Lease, invocation_id: str, failure: AttemptFailure, *,
                       clock: Callable[[], int], policy: RetryPolicy = RetryPolicy()) -> bool:
        """练习 3。持最后一张有效票据，在一个事务内记录失败并结束本次领取。

        先校验分类和脱敏文案。取得写锁后再读取时钟，同 finish 复核配置、版本、
        owner、epoch 和完整截止时间。只允许修改本代、同一 invocation 的 STARTED。
        失租或重复提交返回 False，绝不修改新持有人的步骤。

        明确可重试且有余额才回到 PENDING 并设置 next_retry_at。结果未知时写
        STEP_PAUSED，永久失败或耗尽次数时用 EXECUTION_BLOCKED。清租约、更新任务
        版本、写 outbox 和日志必须一起提交，任一失败全回滚。不要再调用 finish。
        """
        raise NotImplementedError("练习 3：原子记录失败并决定暂停、阻塞或重排")

    def adopt(self, ticket: Lease, invocation_id: str, *, result_ref: str,
              clock: Callable[[], int]) -> bool:
        """练习 5。新持有人采纳已独立核验的旧成功凭据，不执行 SDK、不消耗次数。

        调用前在事务外核实受控结果引用、会话和本步产物。事务内复核新票据，
        要求最新记录是同任务、同配置、同 SDK 会话、较早代次的 COMPLETED。
        比对已保存的引用，缺失或不一致就拒绝。仅记录 adopted_epoch，不改原
        epoch 和调用编号。finish 仍需用新票据独立校验本次采纳和候选证据。
        """
        raise NotImplementedError("练习 5：由新持有人采纳已核实的旧结果")
