"""第 06 题 · 心跳练习。先写 LeaseHeartbeat，再把它接到 run_once。

在 agent-workflow 目录分组运行
    ../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.LeaseHeartbeatTests -v
    ../.venv/bin/python -m unittest tests.workflow.heartbeat_lab.RunnerHeartbeatTests -v

第一组使用真实线程、可控节拍和毫秒时钟。第二组只验证调度顺序，不启动线程。
两组都不调用模型。失租和时钟故障用例会验证心跳能安全退出并放弃提交。
"""

import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from unittest.mock import Mock, call, create_autospec, patch

from agent_workflow.workflow.scheduling import heartbeat, runner
from agent_workflow.workflow.diagnostics import exception_trace
from agent_workflow.workflow.domain.errors import LeaseRenewalError
from agent_workflow.workflow.domain.errors import ExecutionInterrupted
from agent_workflow.workflow.execution.contracts import AgentExecutor, WorkerOutcome
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult, WorkerStore
from agent_workflow.workflow.scheduling.heartbeat import LeaseHeartbeat, LeasePolicy
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from tests.sqlite_fixture import prepare_database
from tests.workflow.process_lab import claimed
from tests.workflow.test_workflow_lease import submit_task


# 仅用于让写错的并发逻辑及时暴露。租约使用下面可控的毫秒时间，不依赖机器速度。
TIMEOUT = 5


class TickSignal(Event):
    """替代心跳模块创建的停止信号。每个预设时刻代表一次等待超时。

    例如给出 11_125 和 21_125，前两次 wait 立即返回 False，第三次真正等 stop。
    这样可以检查秒和毫秒的换算，同时保留真实的线程切换和 set 唤醒行为。
    """

    def __init__(self, *ticks):
        super().__init__()
        self.ticks = iter(ticks)
        self.now = 1_125
        self.intervals = []
        self.thread = None
        self.parked = Event()  # 主线程等到此信号，就知道预设节拍已全部处理完。

    def wait(self, timeout=None):
        self.thread = current_thread()
        if self.is_set():
            return True
        self.intervals.append(timeout)
        tick = next(self.ticks, None)
        if tick is not None:
            self.now = tick
            return False
        self.parked.set()
        if not super().wait(TIMEOUT):
            raise TimeoutError("心跳仍在等待，请检查 stop 是否先发信号再等待线程退出")
        return True


class LeaseHeartbeatTests(unittest.TestCase):
    """只使用 start 和 stop 驱动心跳。不要在测试主线程直接调用 _renew_loop。"""

    def setUp(self):
        self.store = create_autospec(WorkerStore, instance=True, spec_set=True)
        self.ticket = replace(claimed().ticket, lease_until=31_125)
        self.policy = LeasePolicy(ttl_ms=30_000, renew_interval_ms=10_000)

    def make_heartbeat(self, *ticks):
        # 只替换 heartbeat.py 已导入的 Event，绝不修改 threading.Thread 自己的同步机制。
        self.signal = TickSignal(*ticks)
        self.enterContext(patch.object(heartbeat, "Event", return_value=self.signal))
        # 自测断言失败时也唤醒等待线程，避免残留线程影响下一项练习。
        self.addCleanup(self.release_thread)
        return LeaseHeartbeat(store=self.store, ticket=self.ticket, policy=self.policy,
                              now_ms=lambda: self.signal.now)

    def release_thread(self):
        self.signal.set()
        thread = self.signal.thread
        if thread is not None and thread is not current_thread():
            thread.join(TIMEOUT)

    def test_stop_before_first_tick_returns_original_ticket(self):
        """首次心跳前任务已完成时，停止线程后可用仍有效的原票据提交，不需要额外续租。"""
        # 第一个断点。短任务在首次等待期间结束，不能为了收尾再续租一次。
        heartbeat = self.make_heartbeat()
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT), "没有进入首次等待")
        self.assertIsNot(self.signal.thread, current_thread())
        self.assertEqual(heartbeat.stop(), self.ticket)
        self.assertEqual(self.signal.intervals, [10.0])
        self.assertFalse(self.signal.thread.is_alive())
        self.store.renew.assert_not_called()

    def test_invalid_interval_is_rejected_before_start(self):
        """无效的心跳间隔必须在启动线程前被拒绝，避免空转或错过续租期限。"""
        # 周期为零会空转。等到租期结束才发第一次心跳已经太晚。
        # 不让错误实现真的启动一个零间隔循环。
        self.enterContext(patch.object(LeaseHeartbeat, "_renew_loop"))
        for interval in (0, -1, 30_000, 30_001, True, 1.5):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    policy = LeasePolicy(ttl_ms=30_000, renew_interval_ms=interval)
                    LeaseHeartbeat(store=self.store, ticket=self.ticket, policy=policy,
                                   now_ms=lambda: 1_125).start()
        self.store.renew.assert_not_called()

    def test_start_twice_cannot_replace_running_thread(self):
        """同一个心跳对象重复启动时不能替换正在运行的线程，避免多线程争用同一票据。"""
        # 第二次 start 不能覆盖第一次的线程句柄，否则 stop 无法回收原线程。
        heartbeat = self.make_heartbeat()
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT))
        first = self.signal.thread
        with self.assertRaises(RuntimeError):
            heartbeat.start()
        self.assertEqual(heartbeat.stop(), self.ticket)
        self.assertFalse(first.is_alive())

    def test_clock_error_before_renew_must_not_return_old_ticket(self):
        """续租前读取时钟失败时不能退回旧票据，主线程应获知心跳故障。"""
        # 读取当前时间时已经失败，不能拿旧时间续租，也不能把原票据交回主线程。
        heartbeat = self.make_heartbeat(11_125)
        failed = Event()

        def broken_clock():
            failed.set()
            raise RuntimeError("模拟时钟异常")

        heartbeat.now_ms = broken_clock
        heartbeat.start()
        self.assertTrue(failed.wait(TIMEOUT))
        with self.assertRaisesRegex(LeaseRenewalError, "心跳续租") as caught:
            heartbeat.stop()
        self.assertIsInstance(caught.exception.__cause__, RuntimeError)
        self.store.renew.assert_not_called()
        self.assertFalse(self.signal.thread.is_alive())

    def test_clock_error_during_stop_prevents_submission(self):
        """停止心跳时无法获取当前时间就不能证明租约有效，必须阻止结果提交。"""
        # 正常唤醒后还要检查票据是否到期。时钟不可用时必须保守地拒绝提交。
        heartbeat = self.make_heartbeat()
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT))
        heartbeat.now_ms = Mock(side_effect=RuntimeError("模拟时钟异常"))
        with self.assertRaisesRegex(LeaseRenewalError, "读取时钟") as caught:
            heartbeat.stop()
        self.assertIsInstance(caught.exception.__cause__, RuntimeError)
        self.assertFalse(self.signal.thread.is_alive())
        self.store.renew.assert_not_called()

    def test_two_ticks_use_latest_ticket_and_fresh_time(self):
        """连续两次续租分别读取当前时间，第二次使用上次续租返回的最新票据。"""
        # 改变时间参数，检查循环确实使用传入的 policy。第二次必须拿到第一次的返回值。
        self.policy = LeasePolicy(ttl_ms=45_000, renew_interval_ms=2_500)
        self.ticket = replace(self.ticket, lease_until=46_125)
        first = replace(self.ticket, lease_until=48_625)
        latest = replace(self.ticket, lease_until=51_125)
        self.store.renew.side_effect = [first, latest]
        heartbeat = self.make_heartbeat(3_625, 6_125)
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT))
        self.assertEqual(heartbeat.stop(), latest)
        self.assertEqual(self.signal.intervals, [2.5, 2.5, 2.5])
        self.assertEqual(self.store.method_calls, [
            call.renew(self.ticket, now=3_625, ttl=45_000),
            call.renew(first, now=6_125, ttl=45_000),
        ])
        self.assertFalse(self.signal.thread.is_alive())

    def test_stop_waits_for_an_inflight_renewal(self):
        """停止时若续租写入已经开始，必须等待写入结束并返回更新后的票据。"""
        # 模拟数据库正在写入，只有 stop 发出停止信号后才允许这次 renew 返回。
        # 若主线程提前读票据，会拿到旧的 31_125，正确结果应为 41_125。
        entered = Event()
        latest = replace(self.ticket, lease_until=41_125)
        heartbeat = self.make_heartbeat(11_125)

        def pending_write(ticket, *, now, ttl):
            entered.set()
            # 调用父类的真实等待，不消耗模拟的下一次节拍。
            if not Event.wait(self.signal, TIMEOUT):
                raise TimeoutError("等待 stop 信号超时")
            return latest

        self.store.renew.side_effect = pending_write
        heartbeat.start()
        self.assertTrue(entered.wait(TIMEOUT))
        self.assertEqual(heartbeat.stop(), latest)
        self.assertFalse(self.signal.thread.is_alive())
        self.store.renew.assert_called_once_with(self.ticket, now=11_125, ttl=30_000)

    def check_lost(self, outcome):
        # 先成功一次，第二次失租。即使手里有一张时间尚未到期的票据，也不能再交给 finish。
        failed = Event()
        first = replace(self.ticket, lease_until=41_125)
        heartbeat = self.make_heartbeat(11_125, 21_125, 31_125)

        def renew(ticket, *, now, ttl):
            if now == 11_125:
                return first
            failed.set()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        self.store.renew.side_effect = renew
        heartbeat.start()
        self.assertTrue(failed.wait(TIMEOUT))
        # 不发停止信号，检查心跳在发现失租时是否会自己退出。
        self.signal.thread.join(TIMEOUT)
        self.assertFalse(self.signal.thread.is_alive(), "失租后应主动结束心跳")
        if isinstance(outcome, Exception):
            # 可确认失租返回 None，无法确认的系统错误则要把原异常带回主线程。
            # assertRaises 离开上下文时会清掉异常自身的 traceback，需在捕获处读取。
            try:
                heartbeat.stop()
            except LeaseRenewalError as exc:
                self.assertIs(exc.__cause__, outcome)
                self.assertNotIn("模拟数据库不可用", str(exc))
                trace = exception_trace(exc)
            else:
                self.fail("续租线程发生异常后，stop 必须抛出 LeaseRenewalError")
            # 子线程已退出。主线程仍应能同时定位续租出错的位置和 stop 的重新抛出位置。
            self.assertIn("in _renew_loop", trace)
            self.assertIn("in renew", trace)
            self.assertIn("in stop", trace)
            self.assertNotIn("模拟数据库不可用", trace)
        else:
            self.assertIsNone(heartbeat.stop())
        self.assertEqual(self.store.method_calls, [
            call.renew(self.ticket, now=11_125, ttl=30_000),
            call.renew(first, now=21_125, ttl=30_000),
        ])

    def test_lost_lease_exits_without_reclaiming(self):
        """续租被拒绝后线程主动退出，不能自行重新领取或交回上一张仍在有效期内的票据。"""
        self.check_lost(None)

    def test_database_error_prevents_submission(self):
        """续租写库异常时阻止提交，主线程能够定位子线程异常来源，日志隐藏敏感细节。"""
        self.check_lost(sqlite3.OperationalError("模拟数据库不可用"))

    def test_ticket_expires_while_stopping(self):
        """等待停止期间恰好到期的原票据应作废，不能在关闭时补一次续租。"""
        heartbeat = self.make_heartbeat()
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT))
        self.signal.now = self.ticket.lease_until
        self.assertIsNone(heartbeat.stop())
        self.store.renew.assert_not_called()

    def test_sqlite_finish_accepts_only_the_last_ticket(self):
        """真实数据库只接受最后一张续租票据，旧票据不能完成同一步骤。"""
        # 用真实 SQLite 衔接上一项练习。在旧票据仍未到期时提交，排除时间过期这个原因。
        path = Path(self.enterContext(TemporaryDirectory())) / "heartbeat.sqlite3"
        prepare_database(path)
        self.store = SQLiteWorkerStore(path)
        run_id = submit_task(self.store, "heartbeat", now=1_000)
        self.ticket = self.store.claim(run_id, "execute-1", "A", now=1_125, ttl=30_000)
        self.assertIsNotNone(self.ticket)
        heartbeat = self.make_heartbeat(11_125, 21_125)
        heartbeat.start()
        self.assertTrue(self.signal.parked.wait(TIMEOUT))
        latest = heartbeat.stop()
        self.assertEqual(latest, replace(self.ticket, lease_until=51_125))
        other = SQLiteWorkerStore(path)
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="没有候选提交")
        self.assertFalse(other.finish(self.ticket, now=22_000, result=result))
        self.assertTrue(other.finish(latest, now=22_000, result=result))


class RunnerHeartbeatTests(unittest.TestCase):
    """第二阶段只关心 run_once 的责任。用替身代替心跳，随时可以单独调试。"""

    def setUp(self):
        self.work = claimed()
        self.latest = replace(self.work.ticket, lease_until=60_010)
        self.store = create_autospec(WorkerStore, instance=True, spec_set=True)
        self.store.finish.return_value = True
        self.clock = Mock(return_value=100)
        self.runner = DefaultWorkflowRunner(
            store=self.store, executor=create_autospec(AgentExecutor, instance=True),
            now_ms=self.clock, policy=LeasePolicy(ttl_ms=30_000, renew_interval_ms=7_000),
        )
        self.claim = self.enterContext(patch.object(DefaultWorkflowRunner, "_claim_one",
                                                     return_value=self.work))
        self.result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="没有候选提交")
        self.process = self.enterContext(patch.object(DefaultWorkflowRunner, "_process",
                                                       return_value=self.result))
        self.factory = self.enterContext(patch.object(runner, "LeaseHeartbeat", autospec=True))
        self.heartbeat = self.factory.return_value
        self.heartbeat.stop.return_value = self.latest

        # 把跨对象的调用记到同一条时间线，判断先启动、再执行、最后停止和提交。
        self.trace = Mock()
        self.trace.attach_mock(self.heartbeat.start, "start")
        self.trace.attach_mock(self.process, "process")
        self.trace.attach_mock(self.heartbeat.stop, "stop")
        self.trace.attach_mock(self.store.finish, "finish")

    def test_no_claim_does_not_create_heartbeat(self):
        """没有领取到任务时不创建心跳线程，避免无任务的后台续租。"""
        self.claim.return_value = WorkerOutcome.IDLE
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.IDLE)
        self.factory.assert_not_called()
        self.assertEqual(self.trace.mock_calls, [])

    def test_finish_uses_latest_ticket_and_new_time(self):
        """业务完成后先停止心跳，再使用最新票据和重新读取的时间提交结果。"""
        # stop 可能需要等一次写事务。让时钟在此时跳过原租约的到期点。
        def stopped():
            self.clock.return_value = 35_000
            return self.latest

        self.heartbeat.stop.side_effect = stopped
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.BLOCKED)
        self.factory.assert_called_once_with(store=self.store, ticket=self.work.ticket,
                                              policy=self.runner.policy, now_ms=self.clock)
        self.assertEqual(self.trace.mock_calls, [
            call.start(), call.process(self.work), call.stop(),
            call.finish(self.latest, now=35_000, result=self.result),
        ])

    def test_lost_lease_skips_finish_even_with_a_result(self):
        """即使业务结果已返回，停止心跳时发现失租也必须放弃提交。"""
        self.heartbeat.stop.return_value = None
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.LEASE_LOST)
        self.assertEqual(self.trace.mock_calls, [call.start(), call.process(self.work), call.stop()])
        self.store.finish.assert_not_called()

    def test_interruption_still_stops_before_saving_pause(self):
        """SDK 中断时先收回心跳线程，再以最新票据提交暂停原因。"""
        # 适配器能识别的中断仍按原设计请求暂停，只有最新票据才允许提交。
        self.process.side_effect = ExecutionInterrupted("SDK 返回结果不确定")
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.PAUSED)
        pause = StepResult(event=None, error="SDK 返回结果不确定")
        self.assertEqual(self.trace.mock_calls, [
            call.start(), call.process(self.work), call.stop(),
            call.finish(self.latest, now=100, result=pause),
        ])

    def test_unexpected_error_stops_and_propagates(self):
        """未预期的业务异常仍须停止心跳，即使已失租也要向调用方传递原异常。"""
        # 即使 stop 告知失租，也不能用 finally 中的 return 吞掉业务代码异常。
        self.process.side_effect = ValueError("步骤参数不合法")
        self.heartbeat.stop.return_value = None
        with self.assertRaisesRegex(ValueError, "步骤参数不合法"):
            self.runner.run_once("A")
        self.assertEqual(self.trace.mock_calls, [call.start(), call.process(self.work), call.stop()])
        self.store.finish.assert_not_called()

    def test_finish_can_still_reject_the_ticket(self):
        """停止心跳后到实际提交前仍可能丢失租约，数据库拒绝时返回失租结果。"""
        # 停止心跳与提交之间仍有时间差，是否提交成功最终由数据库决定。
        self.store.finish.return_value = False
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.LEASE_LOST)
        self.store.finish.assert_called_once_with(self.latest, now=100, result=self.result)
