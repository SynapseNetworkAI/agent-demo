"""第 06 题的手写位置。复用 sqlite_tasks.py 的连接、短事务与 get，不修改看板写入。

查询和领取共用一套筛选条件。每次领取只占用一次短写事务，模型和测试留在事务外。
任务级状态在 workflow_runs，单步执行权在 workflow_steps，时间线在 workflow_outbox。
设计、字段示例和故障推演见 docs/workflow-worker.md。
"""
import sqlite3
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from ..db_time import lease_parts
from . import state
from .entities import StepKind, StepStatus, WorkflowStep
from .sqlite_tasks import SQLiteTaskStore, _step
from .state import WorkflowEvent, WorkflowState
from .store import Lease, StepResult


class _ClaimConflict(Exception):
    """条件更新没有命中。让异常穿过事务触发回滚，在事务外再返回 None。"""


class SQLiteWorkerStore(SQLiteTaskStore):
    """按 WorkerStore 协议手写。通过普通类继承复用 SQLiteTaskStore 的现有方法。

    支持的步骤类型由启动时的装配决定。第一版只领 EXECUTE，接好独立验收器
    后再开放 VERIFY。尚未实现的交付动作不能因为排在队首就被误领。
    """

    supported_kinds: tuple[StepKind, ...]

    def __init__(self, path: Path, *,
                 profile: str = "local_v1",
                 has_saved_turn: Callable[[str, str], bool] | None = None,
                 supported_kinds: tuple[StepKind, ...] = (StepKind.EXECUTE,)) -> None:
        """初始化父类的数据库路径，保存本进程能处理的步骤类型。

        path 使用工作流配置中的 workflow.database。这里不建表、不启动线程。
        从整个队列中按步骤入队时间选择可执行的工作。
        """
        # 调用父类构造方法，初始化 self.path
        super().__init__(path, profile=profile)
        # VERIFY 等步骤还没有对应的执行器，启动时直接指出错误配置。
        if not supported_kinds or any(kind is not StepKind.EXECUTE for kind in supported_kinds):
            raise ValueError("当前 Worker 只支持 StepKind.EXECUTE，支持列表不能为空")
        self.supported_kinds = supported_kinds
        self.has_saved_turn = has_saved_turn

    def next_step(self, *, now: int) -> WorkflowStep | None:
        """只读查找一个候选。没有可做的工作时返回 None，不在这里等待或休眠。

        先按 supported_kinds、任务阶段、步骤状态和同任务互斥条件过滤，再按
        创建时间与稳定的主键顺序选取。可领取的包括待执行步骤以及已到期的
        RUNNING 步骤。接口使用 Unix 毫秒，SQL 按东八区时间文本和毫秒尾数比较，含等号。
        这里得到的只是某一时刻的快照。即使只有一个 Worker，仍要经过 claim。
        """
        # 断点 3。只读事务结束后，其他 Worker 仍可能先领走这一步。
        with self._transaction(write=False) as db:
            return self._find_candidate(db, now=now)

    def _find_candidate(self, db: sqlite3.Connection, *, now: int,
                        target: tuple[int, str] | None = None) -> WorkflowStep | None:
        """next_step 找队首，claim 在持有写锁的同一连接上复查指定的复合主键。"""
        # 每个问号绑定一个值。只拼接占位符和固定 SQL 片段，业务数据单独传入。
        placeholders = ", ".join("?" for _ in self.supported_kinds)
        params: list[object] = [*self.supported_kinds, self.profile, *lease_parts(now)]
        # next_step 不限定任务。只有 claim 复查已选中的步骤时才传入复合主键。
        target_filter = ""
        if target is not None:
            target_filter = "AND s.run_id = ? AND s.step_id = ?"
            params.extend(target)

        # 两张表都有 kind 和 status。s.kind 是要做的工作，r.status 是整张卡的阶段。
        # PENDING 的 lease_until 为空。只有接管 RUNNING 原步骤时才检查到期时间。
        # 同任务若另有 RUNNING，哪怕已到期也要先恢复那一步，不能跳到新的修复步骤。
        row = db.execute(f"""
            SELECT s.*
            FROM workflow_steps AS s
            INNER JOIN workflow_runs AS r ON r.run_id = s.run_id
            WHERE s.kind IN ({placeholders})
              -- next_step 和 claim 都会进入这里。配置不符时不能抢走另一类 Worker 的工单。
              AND r.harness_profile = ?
              AND r.status IN ('PENDING', 'EXECUTING')
              AND (
                  s.status = 'PENDING'
                  OR (r.status = 'EXECUTING' AND s.status = 'RUNNING'
                      AND (s.lease_until, s.lease_fraction) <= (?, ?))
              )
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_steps AS other
                  WHERE other.run_id = s.run_id
                    AND other.step_id <> s.step_id
                    AND other.status = 'RUNNING'
              )
              {target_filter}
            ORDER BY s.created_at ASC, s.run_id ASC, s.step_id ASC
            LIMIT 1
        """, params).fetchone()
        return None if row is None else _step(row)

    def claim(self, run_id: int, step_id: str, worker: str, *,
              now: int, ttl: int) -> Lease | None:
        """短事务 A。重新核验这一步仍可领取，竞争失败返回 None，不能调用引擎。

        使用父类的写事务。取得写锁后在同一条连接内重读任务与步骤，核对类型、
        状态、过期条件及同任务的其他租约。登记 owner、递增 epoch、设置截止时间。
        仅首次从 PENDING 领取执行步骤时向 transition 提交 CLAIMED。接管过期
        步骤、领取修复或验收步骤均不得重复提交 CLAIMED。

        同时更新任务版本并追加事件。票据中的 run_version 必须是提交后的版本。
        任一条件写入失败都要撤销整个事务。不要在写事务内调用另开连接的 get。
        """
        if not isinstance(worker, str) or not worker.strip() or type(ttl) is not int or ttl <= 0:
            raise ValueError("worker 不能为空，ttl 必须是正整数毫秒")

        try:
            # 断点 4。父类先执行 BEGIN IMMEDIATE，再检查当前数据库中的状态。
            # 两名 Worker 可以读到同一候选，后获得锁的一方会看到前者已提交的租约。
            with self._transaction(write=True) as db:
                step = self._find_candidate(db, now=now, target=(run_id, step_id))
                if step is None:
                    return None
                run = db.execute("""
                    SELECT status, version, retries_left FROM workflow_runs WHERE run_id = ?
                """, (run_id,)).fetchone()
                current = WorkflowState(run["status"])
                next_state = current
                if current is WorkflowState.PENDING:
                    # 断点 5。首次领取才触发状态机。transition 只算结果，下面负责落库。
                    next_state = state.transition(
                        current, WorkflowEvent.CLAIMED, retries_left=run["retries_left"],
                    )
                    event_type = WorkflowEvent.CLAIMED.value
                elif step.status is StepStatus.RUNNING:
                    event_type = "STEP_RECLAIMED"  # 接管过期步骤，保持 EXECUTING。
                else:
                    event_type = "STEP_CLAIMED"  # 领取修复步骤，修复次数已经扣过。

                # 同一个事务内写入三份事实。epoch 区分同一步的新旧持有人，
                # version 区分任务快照。两次 UPDATE 都必须恰好命中一行。
                deadline = now + ttl
                timestamp, fraction = lease_parts(now)
                updated_step = db.execute("""
                    UPDATE workflow_steps
                    SET status = 'RUNNING', owner = ?, epoch = epoch + 1,
                        lease_until = ?, lease_fraction = ?, updated_at = ?
                    WHERE run_id = ? AND step_id = ? AND epoch = ? AND status = ?
                      AND (status = 'PENDING' OR (status = 'RUNNING'
                           AND (lease_until, lease_fraction) <= (?, ?)))
                    RETURNING epoch
                """, (worker, *lease_parts(deadline), timestamp, run_id, step_id,
                      step.epoch, step.status, timestamp, fraction)).fetchone()
                if updated_step is None:
                    raise _ClaimConflict

                updated_run = db.execute("""
                    UPDATE workflow_runs SET status = ?, version = version + 1, updated_at = ?
                    WHERE run_id = ? AND version = ? AND status = ?
                    RETURNING version
                """, (next_state, timestamp, run_id, run["version"], current)).fetchone()
                if updated_run is None:
                    raise _ClaimConflict

                # seq 是这张卡的事件顺序，独立于任务版本。事件插入失败时整批回滚。
                db.execute("""
                    INSERT INTO workflow_outbox
                        (event_id, run_id, seq, event_type, run_version, detail, created_at)
                    SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?
                    FROM workflow_outbox WHERE run_id = ?
                """, (str(uuid4()), run_id, event_type, updated_run["version"],
                      f"已领取步骤 {step_id}，第 {updated_step['epoch']} 次领取", timestamp, run_id))
        except _ClaimConflict:
            return None

        # 退出 with 后提交已成功。数据库异常保留原始堆栈，不能误报为竞争失败。
        return Lease(run_id=run_id, step_id=step_id, owner=worker, epoch=updated_step["epoch"],
                     lease_until=deadline, run_version=updated_run["version"])

    def renew(self, ticket: Lease, *, now: int, ttl: int) -> Lease | None:
        """短事务续租，返回更新了截止时间的票据。到期或被接管后返回 None。

        核对执行中的步骤、持有人、代次、任务版本和有效期。续租只延长执行权，
        不推进任务状态，不增加 epoch 或任务版本，不消耗修复次数，也不刷屏时间线。
        在独立线程续租时，每次使用自己的数据库连接。
        """
        raise NotImplementedError("练习 06：给仍有效的租约续期")

    def finish(self, ticket: Lease, *, now: int, result: StepResult) -> bool:
        """短事务 B。只允许当前有效的执行者提交一次，迟到或重复结果返回 False。

        先重读并核对票据，再核对步骤种类、事件与证据的归属。有效事件交给
        transition 计算下一状态。候选先写入候选表，再更新任务的候选指针。
        若确实进入修复分支，才在这里扣一次修复余额。最后完成当前步骤、清空
        owner 和 lease_until、保留 epoch，并原子保存任务版本、后续步骤和事件。

        没有合法迁移的基础设施错误可用 event=None 暂停，记录 FAILED 与脱敏
        原因，不伪造状态机事件。非法证据要回滚并明确报错，不能当成正常竞争失败。
        本方法不负责保存会话，也不调用模型或其他外部服务。
        """
        # 框架先接通只读执行器能产生的两个出口。查询到回答但没有候选时正常受阻，
        # 接管后证据不明时暂停。下面的候选登记、验收分支继续留给你手写。
        if result.event is None or result.event is WorkflowEvent.EXECUTION_BLOCKED:
            return self._stop_execution(ticket, now=now, result=result)

        # 练习 06。先模仿下面的事务重验，再处理 PATCH_READY。切记等候选入库后
        # 才能更新 candidate_sha，并在同一事务插入 verify-1，切勿在这里调用模型。
        # 后续增加 VERIFIED、TEST_FAILED 和修复轮，验证预算只在真的创建修复时扣减。
        raise NotImplementedError("练习 06：提交有效候选并安排独立验收")

    def _stop_execution(self, ticket: Lease, *, now: int, result: StepResult) -> bool:
        """只处理无候选的停止路径。保留真实轮次，但不生成 VERIFY 或 PR。"""
        # 本地 SDK 已保存的轮次只追加。先在写事务外核验，避免同时占用两个库的锁。
        # 事务内仍要检查任务的会话、版本和租约，防止核验期间执行权发生变化。
        confirmed_session = None
        if result.turn_id is not None and self.has_saved_turn is not None:
            snapshot = self.get(ticket.run_id)
            if snapshot is not None and self.has_saved_turn(snapshot.run.session_id, result.turn_id):
                confirmed_session = snapshot.run.session_id

        timestamp, fraction = lease_parts(now)
        with self._transaction(write=True) as db:
            row = db.execute("""
                SELECT r.retries_left, r.session_id, r.external_session_id
                FROM workflow_steps s JOIN workflow_runs r ON r.run_id=s.run_id
                WHERE s.run_id=? AND s.step_id=? AND s.kind='EXECUTE' AND s.status='RUNNING'
                  AND s.owner=? AND s.epoch=? AND (s.lease_until, s.lease_fraction) > (?, ?) AND r.version=?
                  AND r.status='EXECUTING' AND r.harness_profile=?
            """, (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch, timestamp, fraction,
                  ticket.run_version, self.profile)).fetchone()
            if row is None or ticket.lease_until <= now:
                return False
            if result.candidate or result.report or result.operation:
                raise ValueError("受阻步骤不能携带候选、报告或交付凭据")
            if result.turn_id is not None:
                # 两类 SDK 的凭据来源不同，都必须能追溯到本任务。
                if row["external_session_id"] is not None:
                    evidence = db.execute("""
                        SELECT 1 FROM workflow_agent_turns WHERE run_id=? AND step_id=?
                          AND turn_id=? AND epoch=? AND status='COMPLETED'
                    """, (ticket.run_id, ticket.step_id, result.turn_id, ticket.epoch)).fetchone() is not None
                else:
                    evidence = confirmed_session == row["session_id"]
                if not evidence:
                    raise ValueError("找不到本次执行的轮次凭据")

            # 接管时缺证据只记录暂停，不伪造模型已经执行的事实。任务阶段保持不变。
            status = WorkflowState.EXECUTING
            event = "STEP_PAUSED"
            if result.event is not None:
                status = state.transition(status, result.event, retries_left=row["retries_left"])
                event = result.event.value
            reason = result.error or "未取得可验收的候选提交"
            db.execute("""
                UPDATE workflow_steps SET status='FAILED', owner=NULL, lease_until=NULL, lease_fraction='000',
                    turn_id=?, error=?, updated_at=? WHERE run_id=? AND step_id=?
            """, (result.turn_id, reason, timestamp, ticket.run_id, ticket.step_id))
            db.execute("""
                UPDATE workflow_runs SET status=?, version=version+1, updated_at=? WHERE run_id=?
            """, (status, timestamp, ticket.run_id))
            db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, detail, created_at)
                SELECT ?, ?, COALESCE(MAX(seq),0)+1, ?, ?, ?, ?
                FROM workflow_outbox WHERE run_id=?
            """, (str(uuid4()), ticket.run_id, event, ticket.run_version + 1,
                  reason, timestamp, ticket.run_id))
            return True
