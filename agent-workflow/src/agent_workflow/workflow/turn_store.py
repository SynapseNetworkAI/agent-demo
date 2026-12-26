"""两类 SDK 共用执行凭据。两段短事务之间运行 Agent，不持有 SQLite 写锁。"""

import sqlite3
from collections.abc import Callable
from uuid import uuid4

from ..db_time import db_time, lease_parts
from .entities import (
    AgentAttempt, AttemptErrorCode, AttemptFailure, AttemptStatus, StepStatus, WorkflowRun, WorkflowStep,
)
from .errors import WorkflowDataError
from .recovery import RecoveryAction, RecoveryManager, RetryPolicy
from .runner import ExecutionInterrupted, WorkerOutcome
from .sqlite_tasks import SQLiteTaskStore, _fields
from .state import WorkflowEvent, WorkflowState, transition
from .store import Lease


class ExecutionConflict(ExecutionInterrupted):
    """失租、重复调用或会话不匹配。先核对现场，禁止自动重发。"""


class ExecutionJournal(SQLiteTaskStore):
    """一次登记对应一行。失败事务结束本次领取，采纳事务只授权新持有人补交原成功。"""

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
        # 只读快照即可。write=True 会在查询前申请 SQLite 写锁，和正在写日志的 Worker 竞争。
        with self._transaction() as db:
            return self._latest(db, run_id, step_id)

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
        return AgentAttempt(**data)

    def _check(self, db: sqlite3.Connection, run: WorkflowRun, step: WorkflowStep, now: int) -> int:
        """核实当前持有人的执行权，返回数据库中的尝试上限，避免沿用领取时的旧预算。"""
        # 任务 ID、原绑定、版本、配置和有效租约必须同时匹配。IS 能正确比较两个 NULL。
        row = db.execute("""
            SELECT s.max_attempts FROM workflow_runs r JOIN workflow_steps s ON r.run_id=s.run_id
            WHERE r.run_id=? AND r.session_id=? AND r.version=? AND r.harness_profile=?
              AND r.external_session_id IS ?
              AND r.status='EXECUTING' AND s.step_id=? AND s.kind='EXECUTE'
              AND s.status='RUNNING' AND s.owner=? AND s.epoch=?
              AND (s.lease_until, s.lease_fraction) > (?, ?)
        """, (run.run_id, run.session_id, run.version, self.profile, run.external_session_id,
              step.step_id, step.owner, step.epoch, *lease_parts(now))).fetchone()
        if not row or step.run_id != run.run_id or run.harness_profile != self.profile:
            raise ExecutionConflict("执行权已失效、会话绑定或执行配置已改变")
        return row["max_attempts"]

    def _next_attempt_no(self, db: sqlite3.Connection, run: WorkflowRun, step: WorkflowStep,
                         *, max_attempts: int) -> int:
        """仅在 begin 持有写锁时分配序号。这个方法不提交事务，也不发起 SDK 调用。"""
        latest = self._latest(db, run.run_id, step.step_id)
        if latest is None:
            # 上一代可能领取后就退出了。即使 epoch 已经是 2，第一次实际登记仍从 1 开始。
            return 1

        # 每次领取只允许登记一次。即使同一个 Worker 续租多次，epoch 也不会改变。
        if latest.epoch >= step.epoch:
            raise ExecutionConflict("该步骤已在当前或更新的领取代次登记，禁止重复发送")
        if latest.harness_profile != self.profile:
            raise ExecutionConflict("上次尝试的执行配置与当前配置不一致")
        # 首次成功前还没有绑定会话，安全失败后可以新建 SDK 会话。
        # 工单已经绑定时，本次与上次的会话都必须匹配原绑定。
        if run.external_session_id is not None and latest.sdk_session_id != run.external_session_id:
            raise ExecutionConflict("上次尝试的 SDK 会话与工单绑定不一致")

        # 领取时已核对 next_retry_at。现在用锁内读取的最新证据与预算复核重试资格。
        # 只有明确失败、可安全重做且次数未满才会得到 RETRY。其他动作都不能新增调用。
        action = RecoveryManager().decide(latest, max_attempts=max_attempts)
        if action is not RecoveryAction.RETRY:
            raise ExecutionConflict(f"上次尝试不允许重发，恢复决策为 {action.value}")

        # 同一步的 attempt_no 为唯一正整数，因此行数等于最大序号才表示从 1 开始连续。
        # 例如只剩 1、3 时不能补写 2 或直接发起 4，应先核实缺失的尝试。
        count = db.execute("""
            SELECT COUNT(*) FROM workflow_agent_turns WHERE run_id = ? AND step_id = ?
        """, (run.run_id, step.step_id)).fetchone()[0]
        if count != latest.attempt_no:
            raise ExecutionConflict("执行尝试序号不连续，请先核对历史记录")
        return latest.attempt_no + 1

    def begin(self, run: WorkflowRun, step: WorkflowStep, sdk_session_id: str,
              prompt: str, clock: Callable[[], int]) -> str:
        """在发送业务输入前新增一条 STARTED，提交成功后返回本次独立的 invocation_id。

        epoch 由 claim 分配，表示第几次领取。attempt_no 只在登记成功时增加。
        重试保留原 step_id 和历次失败记录。登记冲突时抛出 ExecutionConflict，
        调用方必须停止发送，不能复用上一次的 invocation_id 发起新请求。
        """
        if (not sdk_session_id or not sdk_session_id.strip() or sdk_session_id == run.session_id
                or run.external_session_id not in (None, sdk_session_id)):
            raise ExecutionConflict("SDK 句柄与任务绑定不一致")
        invocation = str(uuid4())
        with self._transaction(write=True) as db:
            # BEGIN IMMEDIATE 已经取得写锁。两个连接即使同时传入同一张票据，
            # 后进来的连接也必须重读前者已提交的登记。等锁期间租约可能过期，此时再取时。
            now = clock()
            max_attempts = self._check(db, run, step, now)
            attempt_no = self._next_attempt_no(db, run, step, max_attempts=max_attempts)
            # 不能让新任务接入其他任务的对话，包括另一任务尚未完成的首次调用。
            occupied = db.execute("""
                SELECT 1 FROM workflow_runs r WHERE r.harness_profile=? AND r.run_id<>?
                  AND (r.external_session_id=? OR EXISTS (
                      SELECT 1 FROM workflow_agent_turns t WHERE t.run_id=r.run_id AND t.sdk_session_id=?
                  )) LIMIT 1
            """, (self.profile, run.run_id, sdk_session_id, sdk_session_id)).fetchone()
            if occupied:
                raise ExecutionConflict("SDK 会话已被其他任务使用")
            # 只新增，不覆盖旧行。数据库主键 (run_id, step_id, epoch) 限制同代重复登记，
            # 唯一键 (run_id, step_id, attempt_no) 限制序号重复。冲突时必须检查写入行数。
            inserted = db.execute("""
                INSERT INTO workflow_agent_turns
                (run_id, step_id, invocation_id, epoch, status, prompt_chars, started_at,
                 sdk_session_id, attempt_no, worker_id, harness_profile)
                VALUES (?, ?, ?, ?, 'STARTED', ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
            """, (run.run_id, step.step_id, invocation, step.epoch, len(prompt),
                  db_time(now), sdk_session_id, attempt_no, step.owner, self.profile))
            if inserted.rowcount != 1:
                raise ExecutionConflict("此步骤已有执行记录，先核对结果，禁止重复发送")
        return invocation

    def check_before_input(self, run: WorkflowRun, step: WorkflowStep, clock: Callable[[], int]) -> None:
        """登记与发送之间仍可能失租。新会话和恢复会话均在发送业务输入前复核。"""
        with self._transaction() as db:
            self._check(db, run, step, clock())

    def complete(self, run: WorkflowRun, step: WorkflowStep, invocation: str, *,
                 session_id: str, answer: str, clock: Callable[[], int],
                 turn_id: str | None = None, external_turn: int | None = None,
                 result_ref: str | None = None, finish_reason: str | None = None) -> str:
        """只接收 SDK 成功结果。首次绑定与执行确认必须一起提交或回滚。

        自研 SDK 提供真实轮次 UUID。DeepSeek 的数字序号只在其会话内有效，
        所以工作流沿用调用编号作追踪键，另存 external_turn 供排查。

        result_ref 只接受适配器独立核验的产物引用，与成功回执一起保存。
        没有产物仍可确认 SDK 完成，但接管时不能从回答正文猜测提交。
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
                SET status='COMPLETED', turn_id=?, external_turn=?, answer_chars=?, completed_at=?,
                    result_ref=?, finish_reason=?
                WHERE run_id=? AND step_id=? AND invocation_id=? AND epoch=? AND status='STARTED'
                  AND sdk_session_id=?
            """, (confirmed, external_turn, len(answer), db_time(now), result_ref, finish_reason, run.run_id,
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

    def _held_step(self, db: sqlite3.Connection, ticket: Lease, now: int) -> sqlite3.Row | None:
        """在同一个写事务里核对最终票据。续租只改截止时间，所以只比 owner 和 epoch 不够。"""
        if now >= ticket.lease_until:
            return None
        return db.execute("""
            SELECT s.max_attempts, r.retries_left, r.external_session_id
            FROM workflow_steps s JOIN workflow_runs r ON r.run_id = s.run_id
            WHERE s.run_id = ? AND s.step_id = ? AND s.kind = 'EXECUTE' AND s.status = 'RUNNING'
              AND s.owner = ? AND s.epoch = ? AND (s.lease_until, s.lease_fraction) = (?, ?)
              AND r.version = ? AND r.status = 'EXECUTING' AND r.harness_profile = ?
        """, (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch,
              *lease_parts(ticket.lease_until), ticket.run_version, self.profile)).fetchone()

    def record_failure(self, ticket: Lease, invocation_id: str, failure: AttemptFailure, *,
                       clock: Callable[[], int], policy: RetryPolicy = RetryPolicy()) -> bool:
        """保留只关心提交是否成功的布尔接口。详细分流与写入由同一方法负责。

        先校验分类和脱敏文案。取得写锁后再读取时钟，同 finish 复核配置、版本、
        owner、epoch 和完整截止时间。只允许修改本代、同一 invocation 的 STARTED。
        失租或重复提交返回 False，绝不修改新持有人的步骤。

        明确可重试且有余额才回到 PENDING 并设置 next_retry_at。结果未知时写
        STEP_PAUSED，永久失败或耗尽次数时用 EXECUTION_BLOCKED。清租约、更新任务
        版本、写 outbox 和日志必须一起提交，任一失败全回滚。不要再调用 finish。
        True 只表示失败事实已提交，是否安排重试要看步骤的 next_retry_at。
        """
        outcome = self.record_failure_outcome(ticket, invocation_id, failure, clock=clock, policy=policy)
        return outcome is not WorkerOutcome.LEASE_LOST

    def record_failure_outcome(self, ticket: Lease, invocation_id: str, failure: AttemptFailure, *,
                               clock: Callable[[], int], policy: RetryPolicy = RetryPolicy()) -> WorkerOutcome:
        """返回这笔事务实际提交的分流结果，避免提交后重查时读到其他 Worker 的新状态。"""
        failure.validate()
        with self._transaction(write=True) as db:
            # 1. 等待 SQLite 写锁也会消耗租约时间。拿到锁再取时，等于截止时间即失效。
            now = clock()
            step = self._held_step(db, ticket, now)
            if step is None:
                return WorkerOutcome.LEASE_LOST

            # 2. begin 已经插入一条 STARTED。只更新该行，不能覆盖成功回执或其他代次。
            # RETURNING 取回真实登记序号。单纯接管也会增加 epoch，却不消耗尝试次数。
            timestamp = db_time(now)
            attempt = db.execute("""
                UPDATE workflow_agent_turns
                SET status = ?, error_code = ?, error_message = ?, retryable = ?,
                    finish_reason = ?, result_ref = ?, completed_at = ?
                WHERE run_id = ? AND step_id = ? AND epoch = ? AND invocation_id = ?
                  AND worker_id = ? AND harness_profile = ? AND status = 'STARTED'
                RETURNING attempt_no
            """, (failure.status, failure.error_code, failure.error_message, failure.retryable,
                  failure.finish_reason, failure.result_ref, timestamp, ticket.run_id, ticket.step_id,
                  ticket.epoch, invocation_id, ticket.owner, self.profile)).fetchone()
            if attempt is None:
                return WorkerOutcome.LEASE_LOST  # 未命中，没有任何写入。此后发生异常必须回滚。

            # 3. retryable 描述本次失败是否可安全重做。max_attempts 包含首次调用。
            # retries_left 只用于验收不通过后的修复，这里不消耗它。
            retry_at = None
            if failure.retryable:
                retry_at = policy.next_retry_at(
                    attempt["attempt_no"], now=now, max_attempts=step["max_attempts"],
                )

            run_status = WorkflowState.EXECUTING
            if failure.status is AttemptStatus.UNKNOWN:
                # 可能已经执行了外部操作。暂停步骤，等待核查，不能让轮询再次选中。
                step_status = StepStatus.FAILED
                event_type = "STEP_PAUSED"
                outcome = WorkerOutcome.PAUSED
            elif retry_at is not None:
                # 同一个逻辑步骤回到队列。下一次真正调用前再由 begin 新增尝试。
                step_status = StepStatus.PENDING
                event_type = "STEP_RETRY_SCHEDULED"
                outcome = WorkerOutcome.RETRY_SCHEDULED
            else:
                # 永久失败或尝试次数用尽。由状态机决定工单进入哪个阶段。
                step_status = StepStatus.FAILED
                event = WorkflowEvent.EXECUTION_BLOCKED
                run_status = transition(run_status, event, retries_left=step["retries_left"])
                event_type = event.value
                outcome = WorkerOutcome.BLOCKED

            # 4. 三条路径都结束本次领取。持有同一把写锁，直到事件和版本一起提交。
            updated = db.execute("""
                UPDATE workflow_steps
                SET status = ?, owner = NULL, lease_until = NULL, lease_fraction = '000',
                    error = ?, next_retry_at = ?, updated_at = ?
                WHERE run_id = ? AND step_id = ?
            """, (step_status, failure.error_message, db_time(retry_at) if retry_at is not None else None,
                  timestamp, ticket.run_id, ticket.step_id))
            if updated.rowcount != 1:
                raise WorkflowDataError("记录失败时未能释放执行步骤的租约")
            run = db.execute("""
                UPDATE workflow_runs SET status = ?, version = version + 1, updated_at = ?
                WHERE run_id = ? RETURNING version
            """, (run_status, timestamp, ticket.run_id)).fetchone()
            if run is None:
                raise WorkflowDataError("记录失败时未能更新工单版本")
            written = db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, detail, created_at)
                SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?
                FROM workflow_outbox WHERE run_id = ?
            """, (str(uuid4()), ticket.run_id, event_type, run["version"],
                  failure.error_message, timestamp, ticket.run_id))
            if written.rowcount != 1:
                raise WorkflowDataError("记录失败时未能写入工单事件")
        return outcome

    def adopt(self, ticket: Lease, invocation_id: str, *, result_ref: str,
              clock: Callable[[], int]) -> bool:
        """新持有人采纳已独立核验的旧成功凭据，不执行 SDK、不消耗次数。

        调用前在事务外核实受控结果引用、会话和本步产物。事务内复核新票据，
        要求最新记录是同任务、同配置、同 SDK 会话、较早代次的 COMPLETED。
        比对已保存的引用，缺失或不一致就拒绝。仅记录 adopted_epoch，不改原
        epoch 和调用编号。finish 仍需用新票据独立校验本次采纳和候选证据。
        """
        if not result_ref or not result_ref.strip():
            return False
        with self._transaction(write=True) as db:
            # A 已经 complete，但在 finish 前退出。B 读完产物后可能又等了很久，
            # 因此必须在拿到写锁后重新取时，不能拿核验开始时的时间来判断租约。
            step = self._held_step(db, ticket, clock())
            if step is None or not step["external_session_id"]:
                return False

            # 只允许采纳本步骤最新一次成功。即使调用方传来真实的旧编号，也不能
            # 跳过更新的登记。配置、会话、轮次和受控引用缺一不可。
            latest = self._latest(db, ticket.run_id, ticket.step_id)
            if (latest is None or latest.status is not AttemptStatus.COMPLETED
                    or latest.invocation_id != invocation_id or latest.epoch >= ticket.epoch
                    or latest.harness_profile != self.profile
                    or latest.sdk_session_id != step["external_session_id"]
                    or not latest.turn_id or not latest.turn_id.strip() or latest.result_ref != result_ref):
                return False

            # 同代不能重复采纳。B 也在 finish 前退出时，C 必须重新核实后才能把
            # adopted_epoch 从 2 改为 3。原始 epoch、attempt_no 和调用编号始终不变。
            updated = db.execute("""
                UPDATE workflow_agent_turns SET adopted_epoch = ?
                WHERE run_id = ? AND step_id = ? AND invocation_id = ?
                  AND (adopted_epoch IS NULL OR adopted_epoch < ?)
            """, (ticket.epoch, ticket.run_id, ticket.step_id, invocation_id, ticket.epoch))
            return updated.rowcount == 1
