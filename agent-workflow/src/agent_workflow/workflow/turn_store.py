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
        """练习 1。返回指定工单、指定步骤最近登记的一次 Agent 尝试。

        Worker 接管后需要先找回上次留下的证据，再交给 RecoveryManager 判断。
        本方法只读日志，不领取、不调用 SDK、不判断能否重试，也不改变任何状态。
        查询成功且没有匹配行才返回 None。数据库异常或记录损坏应向上传播，
        否则调用方可能把“无法核实”误判成“从未执行”。

        例如第 1 代发出请求，第 2 代只核查，第 3 代再次登记。此时应返回
        attempt_no 为 2、epoch 为 3 的整条记录，无论它是否已经完成。
        调试入口见 tests.workflow.journal_lab.LatestTests。
        """
        # 1. 沿用父类 SQLiteTaskStore 的只读事务。连接已配置 sqlite3.Row，
        #    可以按列名取值。只查 workflow_agent_turns，无需连接工单或步骤表。
        # 2. 用参数绑定同时限定 run_id 和 step_id。不同工单都可能有 execute-1。
        #    按 attempt_no 从大到小只取第一条。时间可能同秒，epoch 可能跳号。
        #    不过滤 status、当前 epoch 或配置，否则会把未决尝试或旧配置的证据漏掉。
        # 3. 用 fetchone 区分没有行与有行但 turn_id 为空。STARTED 也是有效记录。
        # 4. 参考 sqlite_tasks._step 和 _fields。先将日期文本还原为毫秒并保留
        #    NULL，再将 status、非空 error_code 转成 AttemptStatus、AttemptErrorCode，
        #    把 SQLite 的 0/1 转为真正的 bool。枚举定义在同包的 entities.py。
        # 5. 按字段名构造只读 AgentAttempt。它要求关键字参数，不能依赖表的列顺序。
        #    这里返回的只是查询时的快照。以后在 begin 等写事务中复查时，应把查询
        #    抽成接收已有 db 的私有方法，避免调用 latest 又打开另一条连接。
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
        """登记与发送之间仍可能失租。新会话和恢复会话均在发送业务输入前复核。"""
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
