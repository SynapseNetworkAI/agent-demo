"""第 06 题 · 从只读候选查询到提交领取事务。

在 agent-workflow 目录逐组运行。

    python -m unittest tests.workflow.test_workflow_lease.WorkerStoreInitTests -v
    python -m unittest tests.workflow.test_workflow_lease.NextStepTests -v
    python -m unittest tests.workflow.test_workflow_lease.ClaimTests -v

所有数据都放在每个用例独享的临时文件中。不需要启动模型或真实等待租约到期。
"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_workflow.database import open_database
from agent_workflow.db_time import db_time
from agent_workflow.workflow.domain.entities import StepKind, StepStatus, TaskSpec, WorkflowStep
from agent_workflow.workflow.persistence.sqlite_tasks import SQLiteTaskStore
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowState

from tests.sqlite_fixture import prepare_database


class WorkerStoreInitTests(unittest.TestCase):
    """构造阶段只保存数据库路径和本进程支持的步骤类型。"""

    def setUp(self):
        # 故意不建库。即使初始化成功，也不应创建文件、表或后台 Worker。
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def test_default_supports_only_execute_without_creating_database(self):
        """默认 Worker 只处理执行步骤，构造存储对象不会自行创建数据库。"""
        store = SQLiteWorkerStore(self.path)

        self.assertEqual(store.path, self.path)
        self.assertEqual(store.supported_kinds, (StepKind.EXECUTE,))
        # StrEnum 与同值字符串比较相等，额外确认保存的是枚举成员。
        self.assertIs(store.supported_kinds[0], StepKind.EXECUTE)
        self.assertFalse(self.path.exists())

    def test_explicit_execute_uses_the_existing_task_database(self):
        """看板和 Worker 共用一个文件，继承的 get 应能直接读到已有任务。"""
        prepare_database(self.path)
        run_id = submit_task(SQLiteTaskStore(self.path), "existing", now=10)

        store = SQLiteWorkerStore(self.path, supported_kinds=(StepKind.EXECUTE,))
        self.assertEqual(store.supported_kinds, (StepKind.EXECUTE,))
        snapshot = store.get(run_id)
        if snapshot is None:
            self.fail("Worker 应能从指定路径读到已经提交的任务")
        self.assertIs(snapshot.run.status, WorkflowState.PENDING)
        self.assertEqual(snapshot.steps[0].step_id, "execute-1")

    def test_rejects_empty_supported_kinds(self):
        """未声明任何可执行步骤类型时拒绝构造 Worker 存储，避免启动后永远空转。"""
        # 空集合会让 Worker 永远查不到工作，应该在启动时就暴露配置错误。
        with self.assertRaises(ValueError):
            SQLiteWorkerStore(self.path, supported_kinds=())

    def test_supports_all_implemented_handlers(self):
        """显式配置多种步骤类型时，允许选择所有已提供处理器的类型。"""
        # 显式能力列表支持把测试和交付分配到单独的进程。
        for kinds in (
            (StepKind.VERIFY,),
            (StepKind.EXECUTE, StepKind.DELIVER),
            (StepKind.RECONCILE,),
        ):
            with self.subTest(kinds=kinds):
                self.assertEqual(SQLiteWorkerStore(self.path, supported_kinds=kinds).supported_kinds, kinds)


def submit_task(tasks: SQLiteTaskStore, request_id: str, *, now: int) -> int:
    """复用看板的真实登记逻辑，一次创建会话、任务、execute-1 和 SUBMITTED 事件。"""
    spec = TaskSpec(
        title="修复磁盘告警边界",
        criteria="剩余空间恰好为 20 GiB 时不告警",
        kind="缺陷修复",
        priority="中",
        agent="Code Agent",
        repository="https://github.com/SynapseNetworkAI/agent-demo.git",
        target_branch="main",
    )
    # 同一提交人复用 request_id 会返回原任务，准备多张卡时应使用不同编号。
    run = tasks.create(spec, submitted_by="tester", request_id=request_id, now=now)
    return run.run_id


class NextStepTests(unittest.TestCase):
    """只验证选出了哪一步，以及查询是否改变数据。执行权要等后续 claim 授予。"""

    def setUp(self):
        # 使用同一个临时文件，让准备数据的连接和 Worker 自己打开的连接看到同一份数据。
        # 每个测试结束后先关闭连接，再清理目录，不会读写 config 中的开发数据库。
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        prepare_database(self.path)
        self.db = self.enterContext(closing(open_database(self.path)))
        self.tasks = SQLiteTaskStore(self.path)
        self.worker = SQLiteWorkerStore(self.path)

    def add_pending_step(self, run_id: int, step_id: str, *, created_at: int):
        """只准备额外的待执行步骤。通过默认值保留空持有人、空截止时间和 epoch=0。"""
        with self.db:
            self.db.execute("""
                INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
            """, (run_id, step_id, StepKind.EXECUTE, db_time(created_at), db_time(created_at)))

    def mark_running(self, run_id: int, step_id: str = "execute-1"):
        """模拟已有租约，截止点固定为 30000 毫秒。查询测试与 claim 测试相互独立。"""
        # 两个表都有 status。任务进入 EXECUTING，正在执行的具体步骤才是 RUNNING。
        # with 正常退出时提交，之后 Worker 在另一条连接上可以读到这组测试数据。
        with self.db:
            self.db.execute("""
                UPDATE workflow_runs SET status=?, version=2 WHERE run_id=?
            """, (WorkflowState.EXECUTING, run_id))
            self.db.execute("""
                UPDATE workflow_steps
                SET status=?, owner='worker-a', epoch=1, lease_until=?, updated_at=?
                WHERE run_id=? AND step_id=?
            """, (StepStatus.RUNNING, db_time(30000), db_time(100), run_id, step_id))

    def assert_candidate(self, run_id: int, step_id: str = "execute-1", *, now: int = 1000):
        """用已知的复合主键从原始快照取期望值，不在测试里重新实现筛选或排序。"""
        snapshot = self.tasks.get(run_id)
        if snapshot is None:
            self.fail(f"测试数据中找不到任务 {run_id}")
        expected = next(step for step in snapshot.steps if step.step_id == step_id)

        actual = self.worker.next_step(now=now)
        self.assertIsInstance(actual, WorkflowStep)
        # 全字段对比能发现 JOIN 时误取任务的 status、created_at 或漏掉原租约等问题。
        self.assertEqual(actual, expected)
        self.assertIs(actual.kind, StepKind.EXECUTE)
        self.assertIs(actual.status, expected.status)

    def test_empty_queue_returns_none(self):
        """队列中没有可领取步骤时返回空结果，由上层决定是否等待。"""
        self.assertIsNone(self.worker.next_step(now=1000))

    def test_two_workers_can_read_the_same_step_without_claiming_it(self):
        """两个查询都能返回 execute-1。步骤、任务版本和时间线必须保持原样。"""
        run_id = submit_task(self.tasks, "read-only", now=10)
        before = self.tasks.get(run_id)
        if before is None:
            self.fail("提交后应能读到任务快照")
        events = self.tasks.events(run_id, after_seq=0, limit=20)
        other = SQLiteWorkerStore(self.path)

        self.assert_candidate(run_id)
        self.assertEqual(other.next_step(now=1001), before.steps[0])
        self.assertEqual(self.tasks.get(run_id), before)
        self.assertEqual(self.tasks.events(run_id, after_seq=0, limit=20), events)

    def test_skips_unsupported_kinds_before_taking_one_row(self):
        """先过滤当前 Worker 不支持的步骤，再选择最早的可执行候选，避免被队首阻塞。"""
        # 特意只改变步骤类型，保留可执行的任务阶段，单独检查 supported_kinds 过滤。
        # 若先取队首再判断类型，就会漏掉排在后面的可执行任务。
        for kind in (StepKind.VERIFY, StepKind.DELIVER, StepKind.RECONCILE):
            run_id = submit_task(self.tasks, kind.value, now=10)
            with self.db:
                self.db.execute("UPDATE workflow_steps SET kind=?, purpose=NULL WHERE run_id=?", (kind, run_id))
        available = submit_task(self.tasks, "eligible", now=20)
        self.assert_candidate(available)

    def test_skips_pending_step_of_blocked_task(self):
        """任务已受阻时，即使还留有待执行步骤也不能再次被领取。"""
        # 即使步骤表里还残留 PENDING，需要人工介入的任务也不能自动恢复。
        run_id = submit_task(self.tasks, "blocked", now=10)
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status=? WHERE run_id=?",
                            (WorkflowState.BLOCKED, run_id))
        self.assertIsNone(self.worker.next_step(now=1000))

    def test_stale_execute_step_cannot_restart_verification_or_delivery(self):
        """进入验收、审批和交付阶段后，遗留的执行步骤不能让 Agent 重跑。"""
        run_id = submit_task(self.tasks, "stale", now=10)
        sha = "a" * 40
        # 这些阶段在 schema 中要求存在候选。先保存候选，再更新任务的候选指针，
        # 保持外键和 CHECK 约束开启，不靠关闭数据库检查来制造测试数据。
        with self.db:
            self.db.execute("UPDATE workflow_steps SET status=? WHERE run_id=?",
                            (StepStatus.SUCCEEDED, run_id))
            self.db.execute("""
                INSERT INTO workflow_candidates
                    (run_id, candidate_sha, step_id, source_branch, diff_ref, created_at)
                VALUES (?, ?, 'execute-1', 'agent/test', 'diff-1', '1970-01-01 08:00:00')
            """, (run_id, sha))
        self.add_pending_step(run_id, "execute-2", created_at=30)
        for state in (WorkflowState.VERIFYING, WorkflowState.WAITING_APPROVAL,
                      WorkflowState.DELIVERING, WorkflowState.UNKNOWN,
                      WorkflowState.READY, WorkflowState.CANCELLED):
            with self.subTest(state=state):
                with self.db:
                    self.db.execute("UPDATE workflow_runs SET status=?, candidate_sha=? WHERE run_id=?",
                                    (state, sha, run_id))
                self.assertIsNone(self.worker.next_step(now=1000))

    def test_finished_steps_are_not_candidates(self):
        """成功或失败的终态步骤不参与候选扫描，不能被当成未处理任务。"""
        # 保留 EXECUTING 阶段，避免仅靠任务阶段过滤就碰巧通过测试。
        for status in (StepStatus.SUCCEEDED, StepStatus.FAILED):
            run_id = submit_task(self.tasks, status.value, now=10)
            with self.db:
                self.db.execute("UPDATE workflow_runs SET status=? WHERE run_id=?",
                                (WorkflowState.EXECUTING, run_id))
                self.db.execute("UPDATE workflow_steps SET status=? WHERE run_id=?", (status, run_id))
        self.assertIsNone(self.worker.next_step(now=1000))

    def test_pending_repair_is_eligible_even_with_no_retries_left(self):
        """修复步骤已排队时即使剩余修复次数为零，仍允许执行这次已分配的修复。"""
        # 验收失败时已扣掉最后一次修复机会。execute-2 正是这次获准的修复工作。
        run_id = submit_task(self.tasks, "repair", now=10)
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status=?, retries_left=0 WHERE run_id=?",
                            (WorkflowState.EXECUTING, run_id))
            self.db.execute("UPDATE workflow_steps SET status=? WHERE run_id=?",
                            (StepStatus.SUCCEEDED, run_id))
        self.add_pending_step(run_id, "execute-2", created_at=50)
        self.assert_candidate(run_id, "execute-2")

    def test_lease_expires_exactly_at_deadline_without_changing_owner(self):
        """恰好到期的运行中步骤可以被查询到，但查询本身不会改变租约持有人。"""
        run_id = submit_task(self.tasks, "expiry", now=10)
        self.mark_running(run_id)
        before = self.tasks.get(run_id)

        # 只改变传入的时钟。到期前仍归 A，等于截止时间时就可被选为接管候选。
        self.assertIsNone(self.worker.next_step(now=29999))
        self.assert_candidate(run_id, now=30000)
        self.assert_candidate(run_id, now=30001)
        self.assertEqual(self.tasks.get(run_id), before)

    def test_running_step_blocks_only_its_own_task(self):
        """同一任务的运行中步骤会阻止本任务其他步骤，其他任务仍可调度。"""
        busy = submit_task(self.tasks, "busy", now=10)
        self.mark_running(busy)
        self.add_pending_step(busy, "execute-2", created_at=20)
        free = submit_task(self.tasks, "free", now=30)

        # 同任务的 execute-2 虽然更早，也不能和正在执行的 execute-1 并行。
        # 另一张卡也叫 execute-1，所以互斥范围必须按 run_id 判断。
        self.assert_candidate(free)

    def test_expired_step_takes_precedence_over_its_pending_sibling(self):
        """同任务同时存在到期步骤和待执行步骤时，优先接管已到期的原步骤。"""
        # 人工制造一条更早的待执行记录，避免错误实现仅靠排序也能选中到期的原步骤。
        run_id = submit_task(self.tasks, "recover", now=10)
        self.add_pending_step(run_id, "execute-2", created_at=20)
        self.mark_running(run_id, "execute-2")
        self.assert_candidate(run_id, "execute-2", now=30000)

    def test_orders_by_step_creation_time_before_run_id(self):
        """调度顺序先比较步骤创建时间，较早创建的步骤优先于任务编号较小的步骤。"""
        first = submit_task(self.tasks, "first", now=10)
        second = submit_task(self.tasks, "second", now=20)
        # 第一张卡创建较早，但它的步骤较晚入队。排序必须取步骤表的时间。
        with self.db:
            self.db.execute("UPDATE workflow_steps SET created_at=?, updated_at=? WHERE run_id=?",
                            (db_time(3000), db_time(3000), first))
        self.assert_candidate(second)

    def test_equal_times_use_run_id_then_step_id(self):
        """创建时间相同时按任务号、步骤号稳定排序，保证多次查询结果一致。"""
        # 三条候选的入队时间相同。先比较 run_id，再按 step_id 排序，不能依赖插入顺序。
        first = submit_task(self.tasks, "tie-1", now=10)
        submit_task(self.tasks, "tie-2", now=20)
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status=? WHERE run_id=?",
                            (WorkflowState.EXECUTING, first))
            self.db.execute("UPDATE workflow_steps SET status=? WHERE run_id=?",
                            (StepStatus.SUCCEEDED, first))
        self.add_pending_step(first, "execute-3", created_at=20)
        self.add_pending_step(first, "execute-2", created_at=20)
        self.assert_candidate(first, "execute-2")


class ClaimTests(unittest.TestCase):
    """通过多条真实连接验证互斥、状态迁移和事务回滚。"""

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "claim.sqlite3"
        prepare_database(self.path)
        self.store = SQLiteWorkerStore(self.path)
        self.run_id = submit_task(self.store, "new", now=1)
        self.db = self.enterContext(closing(open_database(self.path)))

    def events(self):
        return self.store.events(self.run_id, after_seq=0, limit=10)

    def test_two_workers_read_one_candidate_but_only_one_gets_a_lease(self):
        """两个 Worker 都能读到同一个候选，但只有一方能取得有效租约并登记领取事件。"""
        # 让两个线程先查到同一条 PENDING，再同时尝试写入。等待点不能放在写锁内部。
        ready = Barrier(2, timeout=5)

        def compete(name):
            store = SQLiteWorkerStore(self.path)
            step = store.next_step(now=10)
            ready.wait()
            return store.claim(step.run_id, step.step_id, name, now=20, ttl=100)

        with ThreadPoolExecutor(max_workers=2) as pool:
            tickets = list(pool.map(compete, ("A", "B")))
        self.assertEqual(tickets.count(None), 1)
        ticket = next(item for item in tickets if item is not None)
        saved = self.store.get(self.run_id)
        self.assertIs(saved.run.status, WorkflowState.EXECUTING)
        self.assertEqual((saved.run.version, saved.run.retries_left), (2, 1))
        self.assertEqual((ticket.epoch, ticket.lease_until, ticket.run_version), (1, 120, 2))
        self.assertEqual(saved.steps[0].owner, ticket.owner)
        self.assertEqual([(e.seq, e.event_type, e.run_version) for e in self.events()],
                         [(1, "SUBMITTED", 1), (2, "CLAIMED", 2)])

    def test_only_expired_original_can_be_reclaimed(self):
        """到期前不得接管，到期后也只能领取原步骤，不能跳到同任务的其他待执行步骤。"""
        self.store.claim(self.run_id, "execute-1", "A", now=10, ttl=100)
        with self.db:
            self.db.execute("""
                INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at)
                VALUES (?, 'execute-2', 'EXECUTE', '1970-01-01 08:00:00', '1970-01-01 08:00:00')
            """, (self.run_id,))
        self.assertIsNone(self.store.claim(self.run_id, "execute-1", "B", now=109, ttl=100))
        self.assertIsNone(self.store.claim(self.run_id, "execute-2", "B", now=110, ttl=100))
        ticket = self.store.claim(self.run_id, "execute-1", "B", now=110, ttl=100)
        self.assertEqual((ticket.owner, ticket.epoch, ticket.run_version), ("B", 2, 3))
        self.assertEqual([e.event_type for e in self.events()], ["SUBMITTED", "CLAIMED", "STEP_RECLAIMED"])

    def test_repair_keeps_executing_without_repeating_claimed(self):
        """领取修复步骤时任务仍处于执行中，记录步骤领取事件，不重复触发首次任务领取。"""
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status='EXECUTING', retries_left=0 WHERE run_id=?",
                            (self.run_id,))
            self.db.execute("UPDATE workflow_steps SET status='SUCCEEDED' WHERE run_id=?", (self.run_id,))
            self.db.execute("""
                INSERT INTO workflow_steps (run_id, step_id, kind, created_at, updated_at)
                VALUES (?, 'execute-2', 'EXECUTE', '1970-01-01 08:00:00', '1970-01-01 08:00:00')
            """, (self.run_id,))
        ticket = self.store.claim(self.run_id, "execute-2", "A", now=50, ttl=100)
        self.assertEqual(ticket.step_id, "execute-2")
        run = self.store.get(self.run_id).run
        self.assertIs(run.status, WorkflowState.EXECUTING)
        self.assertEqual(run.retries_left, 0)
        self.assertEqual(self.events()[-1].event_type, "STEP_CLAIMED")

    def test_claim_checks_eligibility_again_after_query(self):
        """读到候选后若任务状态变化，领取事务重新判断资格，不能直接相信旧快照。"""
        step = self.store.next_step(now=10)
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status='BLOCKED' WHERE run_id=?", (self.run_id,))
        before = self.store.get(self.run_id)
        self.assertIsNone(self.store.claim(step.run_id, step.step_id, "A", now=11, ttl=100))
        self.assertEqual(self.store.get(self.run_id), before)

    def test_invalid_owner_or_duration_cannot_claim(self):
        """持有人标识或租约时长非法时拒绝领取，避免产生无法管理的租约。"""
        for owner, ttl in ((" ", 10), ("A", 0), ("A", -1)):
            with self.subTest(owner=owner, ttl=ttl), self.assertRaises(ValueError):
                self.store.claim(self.run_id, "execute-1", owner, now=10, ttl=ttl)
        self.assertEqual(len(self.events()), 1)

    def test_missed_run_update_rolls_back_the_step(self):
        """更新任务记录没有命中时，同一事务中的步骤领取也必须回滚。"""
        # 让第二次 UPDATE 命中零行。返回 None 之前必须撤销已写入的步骤租约。
        before = self.store.get(self.run_id)
        with self.db:
            self.db.execute("""
                CREATE TRIGGER skip_run BEFORE UPDATE ON workflow_runs
                BEGIN SELECT RAISE(IGNORE); END
            """)
        self.assertIsNone(self.store.claim(self.run_id, "execute-1", "A", now=10, ttl=100))
        self.assertEqual(self.store.get(self.run_id), before)

    def test_failed_event_insert_rolls_back_step_and_task(self):
        """领取事件插入失败时同步撤销任务和步骤变更，避免留下没有事件记录的租约。"""
        before = self.store.get(self.run_id)
        # 人为让第三次写入失败。前两次 UPDATE 必须一起回滚，并向上抛出真实数据库异常。
        with self.db:
            self.db.execute("""
                CREATE TRIGGER reject_claim BEFORE INSERT ON workflow_outbox
                WHEN NEW.event_type = 'CLAIMED'
                BEGIN SELECT RAISE(ABORT, 'event rejected'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "event rejected"):
            self.store.claim(self.run_id, "execute-1", "A", now=10, ttl=100)
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertEqual([event.event_type for event in self.events()], ["SUBMITTED"])
