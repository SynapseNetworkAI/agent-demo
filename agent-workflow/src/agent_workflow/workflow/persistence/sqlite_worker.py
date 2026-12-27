"""第 06 题的手写位置。复用 sqlite_tasks.py 的连接、短事务与 get，不修改看板写入。

查询和领取共用一套筛选条件。每次领取只占用一次短写事务，模型和测试留在事务外。
任务级状态在 workflow_runs，单步执行权在 workflow_steps，时间线在 workflow_outbox。
设计、字段示例和故障推演见 docs/workflow-worker.md。
"""
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from ...db_time import db_time, lease_parts
from ..domain import state
from ..domain.entities import Candidate, StepKind, StepPurpose, StepStatus, WorkflowStep
from ..domain.state import WorkflowEvent, WorkflowState
from ..domain.store import Lease, StepResult
from .completion import enqueue, finish_stage
from .sqlite_tasks import SQLiteTaskStore, _step


class _ClaimConflict(Exception):
    """条件更新没有命中。让异常穿过事务触发回滚，在事务外再返回 None。"""


class SQLiteWorkerStore(SQLiteTaskStore):
    """按 WorkerStore 协议手写。通过普通类继承复用 SQLiteTaskStore 的现有方法。

    默认只领 EXECUTE，生产入口按已装配的处理器声明支持的步骤。
    独立测试进程可以只领取 VERIFY，避免误消费其他队列。
    """

    supported_kinds: tuple[StepKind, ...]

    def __init__(self, path: Path, *,
                 profile: str = "local_v1",
                 clock: Callable[[], int] | None = None,
                 supported_kinds: tuple[StepKind, ...] = (StepKind.EXECUTE,)) -> None:
        """初始化父类的数据库路径，保存本进程能处理的步骤类型。

        path 使用工作流配置中的 workflow.data_root 下的 workflow.sqlite3。这里不建表、不启动线程。
        从整个队列中按步骤入队时间选择可执行的工作。
        """
        # 调用父类构造方法，初始化 self.path
        super().__init__(path, profile=profile)
        if not supported_kinds or any(not isinstance(kind, StepKind) for kind in supported_kinds):
            raise ValueError("必须显式声明支持的 StepKind")
        self.supported_kinds = supported_kinds
        self.clock = clock

    def next_step(self, *, now: int) -> WorkflowStep | None:
        """只读查找一个候选。没有可做的工作时返回 None，不在这里等待或休眠。

        先按 supported_kinds、任务阶段、步骤状态和同任务互斥条件过滤，再按
        创建时间与稳定的主键顺序选取。PENDING 要等到最早重试时间，未设置则立即可领。
        RUNNING 要等到原租约失效。两个时间边界都包含等号。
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
        # 接口传 Unix 毫秒，库中保存固定东八区的日期文本。两个时间条件用同一个 now。
        # next_retry_at 写入前已向上取整到秒，只比较整秒。租约还要比较三位毫秒尾数。
        # 例如重试时间是 09 秒，8_999 毫秒仍是 08 秒，9_000 毫秒才允许领取。
        timestamp, fraction = lease_parts(now)
        params: list[object] = [
            *self.supported_kinds, self.profile,
            timestamp,            # PENDING 的 next_retry_at
            timestamp, fraction,  # RUNNING 的 lease_until 和 lease_fraction
        ]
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
              AND ((s.kind='EXECUTE' AND r.status IN ('PENDING','EXECUTING'))
                OR (s.kind='VERIFY' AND r.status='VERIFYING')
                OR (s.kind='DELIVER' AND r.status='DELIVERING')
                OR (s.kind='RECONCILE' AND r.status='UNKNOWN'))
              AND (
                  -- 首次执行和新修复步骤通常没有等待时间。技术重试到期后重新参与排序。
                  -- 在 LIMIT 之前过滤，避免尚未到期的队首挡住其他工单。
                  (s.status = 'PENDING' AND (s.next_retry_at IS NULL OR s.next_retry_at <= ?))
                  OR (r.status <> 'PENDING' AND s.status = 'RUNNING'
                      AND (s.lease_until, s.lease_fraction) <= (?, ?))
              )
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_steps AS other
                  WHERE other.run_id = s.run_id
                    AND other.step_id <> s.step_id
                    AND other.status = 'RUNNING'
              )
              {target_filter}
            ORDER BY (s.kind='EXECUTE'), s.created_at ASC, s.run_id ASC, s.step_id ASC
            LIMIT 1
        """, params).fetchone()
        return None if row is None else _step(row)

    def claim(self, run_id: int, step_id: str, worker: str, *,
              now: int, ttl: int) -> Lease | None:
        """短事务 A。重新核验这一步仍可领取，竞争失败返回 None，不能调用引擎。

        使用父类的写事务。取得写锁后在同一条连接内重读任务与步骤，核对类型、
        状态、过期条件及同任务的其他租约。登记 owner、递增 epoch、设置截止时间。
        仅工单首次从 PENDING 进入 EXECUTING 时向 transition 提交 CLAIMED。
        重试时回到 PENDING 的是步骤，工单仍为 EXECUTING，不能重复触发状态迁移。

        同时更新任务版本并追加事件。票据中的 run_version 必须是提交后的版本。
        任一条件写入失败都要撤销整个事务。不要在写事务内调用另开连接的 get。
        """
        if not isinstance(worker, str) or not worker.strip() or type(ttl) is not int or ttl <= 0:
            raise ValueError("worker 不能为空，ttl 必须是正整数毫秒")

        try:
            # 断点 4。父类先执行 BEGIN IMMEDIATE，再检查当前数据库中的状态。
            # 两名 Worker 可以读到同一候选，后获得锁的一方会看到前者已提交的租约。
            # 直接传入主键也要经过 _find_candidate，防止绕过退避或沿用已失效的查询结果。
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
                    # 领取新修复步骤或到期的技术重试。两者都没有正在持有的旧租约。
                    event_type = "STEP_CLAIMED"

                # 同一个事务内写入三份事实。epoch 区分同一步的新旧持有人，
                # version 区分任务快照。两次 UPDATE 都必须恰好命中一行。
                # 表约束只允许 PENDING 保留 next_retry_at，必须在切换 RUNNING 时一起清空。
                # 这里只领取执行权。attempt_no 等 begin 登记时才增加，验收修复预算保持不变。
                deadline = now + ttl
                timestamp, fraction = lease_parts(now)
                updated_step = db.execute("""
                    UPDATE workflow_steps
                    SET status = 'RUNNING', owner = ?, epoch = epoch + 1,
                        lease_until = ?, lease_fraction = ?, next_retry_at = NULL, updated_at = ?
                    WHERE run_id = ? AND step_id = ? AND epoch = ? AND status = ?
                      AND (
                          (status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= ?))
                          OR (status = 'RUNNING' AND (lease_until, lease_fraction) <= (?, ?))
                      )
                    RETURNING epoch
                """, (worker, *lease_parts(deadline), timestamp, run_id, step_id,
                      step.epoch, step.status, timestamp, timestamp, fraction)).fetchone()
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
        """给当前 Worker 已经持有的步骤续租。每次调用只尝试一次。

        未来的调用方是 LeaseHeartbeat._renew_loop。主线程可能还在等待 Agent，
        心跳线程定期带着最新的 Lease 来延长期限。首次票据由 claim 返回。

        ticket 是不可变的领取快照。now 为本次检查的 Unix 毫秒时间，ttl 是从
        now 开始计算的有效时长（正整数毫秒）。例如原票据在 31_125 到期，
        在 11_456 续租 30_000 毫秒后，新截止点应为 41_456。

        成功后返回最新票据，交给下一次 renew 或最终的 finish。票据不匹配、
        到期或被接管时返回 None，调用方须停止续租和提交。非法 ttl 抛出
        ValueError。数据库异常向外传播，不能误报成功或当成普通竞争失败。

        单独调试 tests.workflow.renew_lab.RenewTests。设计见 docs/workflow-recovery.md。
        """
        # 1. 校验租约时长。
        # Python 中 bool 是 int 的子类，因此这里使用 type 严格判断。
        # 避免 True 被当作 1 毫秒。
        if type(ttl) is not int or ttl <= 0:
            raise ValueError("ttl 必须是正整数毫秒")

        # 2. 检查当前票据是否已经过期。
        # 到期瞬间即失效，即使暂时没有其他 Worker 接管，
        # 当前 Worker 也不能通过 renew 恢复执行权。
        if now >= ticket.lease_until:
            return None

        # 3. 计算新的租约截止时间。
        # 从当前时间开始计算，避免不断累加剩余租期。
        deadline = now + ttl

        # 4. 开启写事务。
        # _transaction(write=True) 内部使用 BEGIN IMMEDIATE。
        # 先取得 SQLite 写锁，再进行检查和更新。
        # 防止其他 Worker 在检查与更新之间接管当前步骤。
        with self._transaction(write=True) as db:

            # 5. 检查数据库中是否仍然存在符合当前票据的记录。
            #
            # workflow_steps 校验步骤执行权。
            # workflow_runs 校验任务阶段、版本和执行配置。
            #
            # SELECT 1 只判断记录是否存在，不需要加载完整实体。
            match = db.execute("""
                               SELECT 1
                               FROM workflow_steps AS s
                                        JOIN workflow_runs AS r
                                             ON r.run_id = s.run_id

                               WHERE s.run_id = ?
                                 AND s.step_id = ?
                                 -- 同一租约机制覆盖四类步骤，必须匹配当前阶段。
                                 AND ((s.kind='EXECUTE' AND r.status='EXECUTING')
                                   OR (s.kind='VERIFY' AND r.status='VERIFYING')
                                   OR (s.kind='DELIVER' AND r.status='DELIVERING')
                                   OR (s.kind='RECONCILE' AND r.status='UNKNOWN'))
                                 -- 步骤必须仍在执行中
                                 AND s.status = 'RUNNING'
                                 -- 必须属于当前 Worker
                                 AND s.owner = ?
                                 -- 必须属于当前领取代次
                                 AND s.epoch = ?
                                 -- 必须使用最新票据，防止过时的心跳覆盖新租约
                                 AND (s.lease_until, s.lease_fraction) = (?, ?)
                                 -- 任务版本不能发生变化
                                 AND r.version = ?
                                 -- 执行配置仍然匹配
                                 AND r.harness_profile = ?
                               """, (
                                   ticket.run_id,
                                   ticket.step_id,
                                   ticket.owner,
                                   ticket.epoch,
                                   *lease_parts(ticket.lease_until),
                                   ticket.run_version,
                                   self.profile,
                               )).fetchone()

            # 6. 找不到匹配记录，说明票据已经失效。
            # 可能被其他 Worker 接管，或者任务已经结束。
            if match is None:
                return None

            # 7. 续租只能延长租约，不能缩短租约。
            # 必须先完成数据库校验，才能返回原票据。
            if deadline <= ticket.lease_until:
                return ticket

            # 8. 更新租约截止时间。
            # 当前事务仍然持有写锁，其他 Worker 无法插入接管操作。
            #
            # 不修改 owner、epoch、任务版本、修复次数。
            # 不触发状态机，不产生业务事件。
            cursor = db.execute("""
                                UPDATE workflow_steps
                                SET lease_until    = ?,
                                    lease_fraction = ?
                                WHERE run_id = ?
                                  AND step_id = ?
                                """, (
                                    *lease_parts(deadline),
                                    ticket.run_id,
                                    ticket.step_id,
                                ))

            # 9. 确认恰好更新了一条记录。
            if cursor.rowcount != 1:
                return None

        # 10. 离开 with 后，事务已经成功提交。
        # 如果数据库写入或提交失败，异常会向外传播。
        #
        # Lease 是不可变对象，创建新的票据返回。
        return replace(ticket, lease_until=deadline)

    def authorize_send(self, ticket: Lease, operation_id: str, *, now: int, claim_send: bool) -> bool:
        """推送前重查执行权，创建 PR 前原子消费唯一发送资格。心跳可能已换票，按代次核对。"""
        with self._transaction(write=True) as db:
            instant = max(now, self.clock()) if self.clock else now
            held = db.execute("""
                SELECT 1 FROM workflow_steps s JOIN workflow_runs r USING(run_id)
                JOIN workflow_operations o ON o.run_id=r.run_id AND o.candidate_sha=r.candidate_sha
                JOIN workflow_approvals a ON a.run_id=o.run_id AND a.candidate_sha=o.candidate_sha
                WHERE s.run_id=? AND s.step_id=? AND s.kind='DELIVER' AND s.status='RUNNING'
                  AND s.owner=? AND s.epoch=? AND (s.lease_until,s.lease_fraction)>(?,?)
                  AND r.version=? AND r.status='DELIVERING' AND r.harness_profile=?
                  AND o.operation_id=? AND o.status='PENDING' AND a.decision='APPROVE'
                  AND a.report_verdict='PASS'
            """, (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch,
                  *lease_parts(instant), ticket.run_version, self.profile, operation_id)).fetchone()
            if not held:
                return False
            if claim_send:
                db.execute("UPDATE workflow_operations SET status='SENDING',updated_at=? WHERE operation_id=?",
                           (db_time(instant), operation_id))
            return True

    def finish(self, ticket: Lease, *, now: int, result: StepResult) -> bool:
        """提交一次步骤的结果。返回 True 表示本步骤已落库，整张工单可能仍在等待验收。

        run_once 在模型调用结束后才进入这里。过期、被接管或重复提交返回 False。
        证据不匹配或数据库写入失败时抛出异常，整个事务回滚。这里不调用模型或验收器。
        """
        # 1. 到期瞬间票据已经失效。数据库保存到秒，租约还要核对三位毫秒尾数。
        if ticket.lease_until <= now:
            return False
        with self._transaction(write=True) as db:
            # BEGIN IMMEDIATE 已经取得写锁。重新读任务和步骤，不能沿用执行前的快照。
            # 常驻 Worker 会传入时钟。等锁时即便刚好到期，也不能提交上一代的结果。
            if self.clock is not None:
                now = max(now, self.clock())
                if now >= ticket.lease_until:
                    return False
            timestamp = db_time(now)
            # 所有步骤共用同一把写锁。先校验最新票据，再决定走哪个事务分支。
            held = db.execute("""
                SELECT r.status, r.candidate_sha, r.retries_left, s.purpose, s.kind, s.max_attempts
                FROM workflow_steps s JOIN workflow_runs r ON r.run_id=s.run_id
                WHERE s.run_id=? AND s.step_id=? AND s.status='RUNNING' AND s.owner=? AND s.epoch=?
                  AND (s.lease_until,s.lease_fraction)=(?,?) AND r.version=? AND r.harness_profile=?
            """, (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch,
                  *lease_parts(ticket.lease_until), ticket.run_version, self.profile)).fetchone()
            if not held or StepKind(held["kind"]) not in self.supported_kinds:
                return False
            if held["kind"] != StepKind.EXECUTE:
                # 有效票据也不能越过阶段，例如在交付时补交之前的验收报告。
                if held["status"] != StepKind(held["kind"]).running_state:
                    return False
                finish_stage(db, ticket, held, now, result)
                return True
            # LEFT JOIN 允许执行中断时没有已确认的轮次；成功提交候选则必须能匹配到它。
            # 新执行认原 epoch。旧结果必须由当前代次明确采纳，下一代不能继承上次的批准。
            run = db.execute("""
                SELECT r.status, r.retries_left, r.candidate_sha, t.turn_id AS confirmed_turn_id,
                       t.result_ref, t.adopted_epoch
                FROM workflow_steps s JOIN workflow_runs r ON r.run_id = s.run_id
                LEFT JOIN workflow_agent_turns t
                  ON t.run_id = s.run_id AND t.step_id = s.step_id AND t.harness_profile = r.harness_profile
                 AND t.sdk_session_id = r.external_session_id AND t.status = 'COMPLETED'
                 AND (t.epoch = s.epoch OR (t.epoch < s.epoch AND t.adopted_epoch = s.epoch
                                            AND length(trim(t.result_ref)) > 0))
                WHERE s.run_id = ? AND s.step_id = ? AND s.kind = 'EXECUTE' AND s.status = 'RUNNING'
                  AND s.owner = ? AND s.epoch = ? AND (s.lease_until, s.lease_fraction) = (?, ?)
                  AND r.version = ? AND r.status = 'EXECUTING' AND r.harness_profile = ?
            """, (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch,
                  *lease_parts(ticket.lease_until), ticket.run_version, self.profile)).fetchone()
            if run is None:
                return False

            # 2. Worker 提交的是步骤证据。任务状态由状态机决定，不能直接信任传入的结果。
            if result.report is not None or result.operation is not None:
                raise ValueError("执行步骤不能携带验收报告或交付凭据")
            if result.turn_id is not None and result.turn_id != run["confirmed_turn_id"]:
                raise ValueError("找不到本次执行的轮次凭据")
            if run["adopted_epoch"] is not None and result.event is not WorkflowEvent.PATCH_READY:
                raise ValueError("已采纳的成功回执只能补交候选")

            current = WorkflowState(run["status"])
            candidate_sha = run["candidate_sha"]  # 修复受阻时保留上一版候选，不能清空。
            if result.event is WorkflowEvent.PATCH_READY:
                if not result.turn_id or result.candidate is None or result.error is not None:
                    raise ValueError("PATCH_READY 需要已确认的轮次和候选，不能同时携带错误")
                # 适配器保存的 Git 引用必须仍指向本次提交，防止核验后被替换成其他候选。
                ref = run["result_ref"]
                if ref and ref.startswith("git:") and ref != result.candidate.result_ref:
                    raise ValueError("候选提交与已确认的结果引用不一致")
                # 先登记候选，workflow_runs.candidate_sha 的外键才能指向该提交。
                self._save_candidate(db, ticket, result.candidate)
                candidate_sha = result.candidate.candidate_sha
                step_status = StepStatus.SUCCEEDED
                error = None
                detail = f"候选提交 {candidate_sha} 已登记，等待独立验收"
            elif result.event is None or result.event is WorkflowEvent.EXECUTION_BLOCKED:
                if result.candidate is not None:
                    raise ValueError("暂停或受阻的步骤不能携带候选")
                step_status = StepStatus.FAILED
                error = result.error or "未取得可验收的候选提交"
                detail = error
            else:
                raise ValueError(f"执行步骤不支持事件 {result.event}")

            # 3. 暂停只写时间线，保留任务阶段。其余事件交给已有状态机。
            # 首份开发提交先交给测试 Agent。测试或修复产生的新提交才进入独立验收。
            write_tests = result.event is WorkflowEvent.PATCH_READY and held["purpose"] == StepPurpose.DEVELOP
            if write_tests:
                new_state = state.transition(current, WorkflowEvent.CODE_READY, retries_left=run["retries_left"])
                event_type = WorkflowEvent.CODE_READY.value
                detail = f"开发提交 {candidate_sha} 已登记，等待测试 Agent 编写用例"
                db.execute("UPDATE workflow_runs SET external_session_id=NULL WHERE run_id=?", (ticket.run_id,))
            elif result.event is None:
                new_state = current
                event_type = "STEP_PAUSED"
            else:
                new_state = state.transition(current, result.event, retries_left=run["retries_left"])
                event_type = result.event.value

            # 4. 结束本次领取。保留 epoch 和轮次供追溯，释放持有人和截止时间。
            db.execute("""
                UPDATE workflow_steps SET status = ?, owner = NULL, lease_until = NULL,
                    lease_fraction = '000', turn_id = ?, error = ?, updated_at = ?
                WHERE run_id = ? AND step_id = ?
            """, (step_status, result.turn_id, error, timestamp, ticket.run_id, ticket.step_id))
            db.execute("""
                UPDATE workflow_runs SET status = ?, candidate_sha = ?, version = version + 1, updated_at = ?
                WHERE run_id = ?
            """, (new_state, candidate_sha, timestamp, ticket.run_id))

            # 5. 只登记下一步，由后续调度独立领取。完成执行不消耗修复预算。
            if write_tests:
                enqueue(db, ticket.run_id, StepKind.EXECUTE, timestamp, StepPurpose.WRITE_TESTS)
            elif result.event is WorkflowEvent.PATCH_READY:
                enqueue(db, ticket.run_id, StepKind.VERIFY, timestamp)

            # 6. 事件写入失败也必须撤销候选、任务更新和验收步骤。异常交给事务上下文回滚。
            db.execute("""
                INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, detail, created_at)
                SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?
                FROM workflow_outbox WHERE run_id = ?
            """, (str(uuid4()), ticket.run_id, event_type, ticket.run_version + 1,
                  detail, timestamp, ticket.run_id))
        return True

    @staticmethod
    def _save_candidate(db: sqlite3.Connection, ticket: Lease, candidate: Candidate) -> None:
        """复用 finish 的连接。只接受本次执行产生的候选，不覆盖旧版本的记录。"""
        candidate.validate(ticket.run_id, ticket.step_id)
        db.execute("""
            INSERT INTO workflow_candidates
                (run_id, candidate_sha, step_id, source_branch, diff_ref, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (candidate.run_id, candidate.candidate_sha, candidate.step_id,
              candidate.source_branch, candidate.diff_ref, db_time(candidate.created_at)))
