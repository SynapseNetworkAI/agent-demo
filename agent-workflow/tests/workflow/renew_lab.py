"""第 06 题 · 手写 SQLiteWorkerStore.renew，先看断言，再在方法入口打断点。

在 agent-workflow 目录运行
    ../.venv/bin/python -m unittest tests.workflow.renew_lab.RenewTests -v

每个用例使用独立临时库和明确的毫秒时间，不等待真实时钟，不启动 Agent。
单次续租通过后，再到 heartbeat_lab.py 练习周期续租和线程收尾。
"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_workflow.database import open_database
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class RenewTests(unittest.TestCase):
    """A 在 1_125 ms 领取，原租约到 31_125 ms。B 通过另一条连接竞争同一步。"""

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "renew.sqlite3"
        prepare_database(self.path)
        self.a = SQLiteWorkerStore(self.path)
        self.b = SQLiteWorkerStore(self.path)
        self.run_id = submit_task(self.a, "renew", now=1_000)
        self.ticket = self.a.claim(self.run_id, "execute-1", "A", now=1_125, ttl=30_000)
        self.assertIsNotNone(self.ticket)
        self.assertEqual(self.ticket.lease_until, 31_125)
        self.before = self.b.get(self.run_id)
        self.events = self.b.events(self.run_id, after_seq=0, limit=10)

    def assert_unchanged(self):
        """用另一个连接读回业务数据，核对拒绝续租时没有影响任务、步骤或事件。"""
        self.assertEqual(self.b.get(self.run_id), self.before)
        self.assertEqual(self.b.events(self.run_id, after_seq=0, limit=10), self.events)

    def test_renew_extends_only_the_deadline(self):
        """正常续租只延长截止时间，任务版本、持有人和领取代次保持不变。"""
        # 第一个断点放在这里。预期从本次 now 开始计算 30 秒，避免反复累加剩余租期。
        renewed = self.a.renew(self.ticket, now=11_456, ttl=30_000)
        self.assertEqual(renewed, replace(self.ticket, lease_until=41_456))
        self.assertEqual(self.ticket.lease_until, 31_125)

        # 只改变步骤的截止时间。快照中的版本、修复次数、epoch、业务时间都应保持不变。
        step = replace(self.before.steps[0], lease_until=41_456)
        self.assertEqual(self.b.get(self.run_id), replace(self.before, steps=(step,)))
        self.assertEqual(self.b.events(self.run_id, after_seq=0, limit=10), self.events)
        with closing(open_database(self.path)) as db:
            stored = db.execute("SELECT lease_until, lease_fraction FROM workflow_steps").fetchone()
        self.assertEqual(stored, ("1970-01-01 08:00:41", "456"))

    def test_valid_ticket_never_shortens_its_deadline(self):
        """续租计算出的截止时间更早时，不缩短当前票据原有的有效期。"""
        # 配置变短或同一毫秒重复触发，可以继续持有原票据。None 专门表示无法续租。
        for ttl in (1_000, 20_000):
            with self.subTest(ttl=ttl):
                self.assertEqual(self.a.renew(self.ticket, now=11_125, ttl=ttl), self.ticket)
                self.assert_unchanged()

    def test_invalid_ttl_is_rejected(self):
        """非正租约时长不能用于续期，避免生成一张立即过期的票据。"""
        for ttl in (0, -1, 1.5, True):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.a.renew(self.ticket, now=11_456, ttl=ttl)
        self.assert_unchanged()

    def test_one_millisecond_before_expiry_still_works(self):
        """距离到期还有一毫秒时原持有人仍可续租，保留时间边界精度。"""
        # 31_124 与 31_125 的日期文本相同，只比较秒会误判过期。
        renewed = self.a.renew(self.ticket, now=31_124, ttl=30_000)
        self.assertEqual(renewed, replace(self.ticket, lease_until=61_124))
        self.assertIsNone(self.b.next_step(now=31_125))
        self.assertIsNone(self.b.claim(self.run_id, "execute-1", "B", now=61_123, ttl=30_000))
        self.assertIsNotNone(self.b.claim(self.run_id, "execute-1", "B", now=61_124, ttl=30_000))

    def test_at_or_after_expiry_cannot_revive_lease(self):
        """到期时刻及之后禁止续期，旧 Worker 不能通过迟到心跳恢复执行权。"""
        for now in (31_125, 31_126):
            with self.subTest(now=now):
                self.assertIsNone(self.a.renew(self.ticket, now=now, ttl=30_000))
                self.assert_unchanged()

    def test_every_ticket_field_and_profile_must_match(self):
        """续租必须核对票据中的各项身份信息和执行配置，任何一项不符都应拒绝。"""
        # 每次只改变一个字段，避免某个条件被其他不匹配的字段掩盖。
        for change in (
            {"run_id": self.run_id + 1}, {"step_id": "execute-2"}, {"owner": "B"},
            {"epoch": 2}, {"run_version": 1}, {"lease_until": 31_126},
        ):
            with self.subTest(change=change):
                forged = replace(self.ticket, **change)
                self.assertIsNone(self.a.renew(forged, now=11_456, ttl=30_000))
                self.assert_unchanged()
        other = SQLiteWorkerStore(self.path, profile="ds_v1")
        self.assertIsNone(other.renew(self.ticket, now=11_456, ttl=30_000))
        self.assert_unchanged()

    def test_task_must_still_be_executing(self):
        """任务已离开执行阶段时，即使票据尚未到期也不能继续为原步骤续租。"""
        # 只改变任务阶段，故意保留旧版本和 RUNNING 步骤，验证会同时核对两张表。
        with closing(open_database(self.path)) as db, db:
            db.execute("UPDATE workflow_runs SET status='BLOCKED' WHERE run_id=?", (self.run_id,))
        blocked = self.b.get(self.run_id)
        self.assertIsNone(self.a.renew(self.ticket, now=11_456, ttl=30_000))
        self.assertEqual(self.b.get(self.run_id), blocked)

    def test_only_latest_ticket_can_renew_and_finish(self):
        """续租成功后原票据立即失效，后续续租与完成都只能使用最新票据。"""
        first = self.a.renew(self.ticket, now=11_456, ttl=30_000)
        self.assertIsNotNone(first)
        # 原票据按时间还没到期，但它的截止点已经不是数据库里的最新值。
        self.assertIsNone(self.a.renew(self.ticket, now=21_789, ttl=30_000))
        latest = self.a.renew(first, now=21_789, ttl=30_000)
        self.assertEqual(latest, replace(self.ticket, lease_until=51_789))
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="没有候选提交")
        self.assertFalse(self.a.finish(first, now=22_000, result=result))
        self.assertTrue(self.a.finish(latest, now=22_000, result=result))
        self.assertIsNone(self.a.renew(latest, now=23_000, ttl=30_000))

    def test_same_worker_name_does_not_restore_old_epoch(self):
        """同名 Worker 重新领取也会产生新代次，不能用旧代次票据继续续租。"""
        # 模拟同名进程重启。旧请求进入数据库前曾阻塞，手里的 now 还停留在到期前。
        current = self.b.claim(self.run_id, "execute-1", "A", now=31_125, ttl=30_000)
        self.assertEqual(current.epoch, 2)
        taken_over = self.b.get(self.run_id)
        self.assertIsNone(self.a.renew(self.ticket, now=31_124, ttl=60_000))
        self.assertEqual(self.b.get(self.run_id), taken_over)
        self.assertEqual(self.b.renew(current, now=41_125, ttl=30_000),
                         replace(current, lease_until=71_125))

    def test_two_heartbeats_cannot_both_replace_the_same_ticket(self):
        """两个心跳用同一张旧票据并发续租时，最多一方能成功更新截止时间。"""
        # 同一份旧票据被两个线程拿到，只有第一个提交者能延长它。后到者不能覆盖新截止点。
        ready = Barrier(2, timeout=5)

        def beat(now):
            store = SQLiteWorkerStore(self.path)
            ready.wait()
            return store.renew(self.ticket, now=now, ttl=30_000)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(beat, (11_456, 11_457)))
        self.assertEqual(results.count(None), 1)
        index = 0 if results[0] is not None else 1
        winner = results[index]
        self.assertEqual(winner, replace(self.ticket, lease_until=(41_456, 41_457)[index]))
        self.assertEqual(self.b.get(self.run_id).steps[0].lease_until, winner.lease_until)

    def test_renew_and_takeover_have_only_one_winner(self):
        """原持有人续租与新 Worker 到期接管并发发生时，最终只能有一个有效持有人。"""
        # A 在截止前 1 ms 读钟，B 在截止时读钟。两条连接实际拿到写锁的顺序未知。
        ready = Barrier(2, timeout=5)

        def heartbeat():
            ready.wait()
            return self.a.renew(self.ticket, now=31_124, ttl=30_000)

        def takeover():
            ready.wait()
            return self.b.claim(self.run_id, "execute-1", "B", now=31_125, ttl=30_000)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(heartbeat), pool.submit(takeover)
            renewed, claimed = a.result(), b.result()
        self.assertNotEqual(renewed is None, claimed is None)
        after = self.b.get(self.run_id)
        step = after.steps[0]
        if renewed is not None:
            self.assertEqual(renewed, replace(self.ticket, lease_until=61_124))
            self.assertEqual((step.owner, step.epoch, step.lease_until), ("A", 1, 61_124))
            self.assertEqual((after.run.version, after.last_seq), (2, 2))
        else:
            self.assertEqual((step.owner, step.epoch, step.lease_until), ("B", 2, 61_125))
            self.assertEqual((after.run.version, after.last_seq), (3, 3))

    def test_database_error_rolls_back_and_propagates(self):
        """续租事务发生数据库异常时恢复原截止时间，并将错误传递给调用方。"""
        # 模拟数据库写入失败。调用方需要区分数据库不可用与正常失租。
        with closing(open_database(self.path)) as db:
            db.execute("""CREATE TRIGGER reject_renew AFTER UPDATE OF lease_until ON workflow_steps
                          BEGIN SELECT RAISE(FAIL, '模拟续租失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.a.renew(self.ticket, now=11_456, ttl=30_000)
        self.assert_unchanged()
