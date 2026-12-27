"""沿真实 Worker 调用链验证异常边界。只使用临时 SQLite 和可控替身，不访问外部模型。"""

import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, call, create_autospec, patch

from agent_workflow.workflow.domain.errors import (
    ConfigurationError, ExecutorUnavailableError, LeaseRenewalError, WorkflowDataError,
)
from agent_workflow.workflow.execution.contracts import AgentExecutor, HealthCheckResult, WorkerOutcome, WorkflowRunner
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.store import WorkerStore
from agent_workflow.workflow.scheduling.heartbeat import LeaseHeartbeat
from agent_workflow.workflow.scheduling.polling import PollingWorker
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from agent_workflow.workflow.worker import main
from tests.sqlite_fixture import prepare_database
from tests.workflow.process_lab import claimed
from tests.workflow.test_workflow_lease import submit_task


class SnapshotTests(unittest.TestCase):
    """用同一张票据分别模拟仓储返回错误数据和另一名 Worker 正常接管。"""

    def setUp(self):
        self.work = claimed()
        self.store = create_autospec(WorkerStore, instance=True)
        self.store.next_step.return_value = self.work.step
        self.store.claim.return_value = self.work.ticket
        self.store.get.return_value = self.work.snapshot
        self.executor = create_autospec(AgentExecutor, instance=True)
        self.executor.health_check.return_value = HealthCheckResult(True, "离线就绪")
        self.runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)

    def tearDown(self):
        # 以下所有场景都必须在业务输入前停止。可疑凭据同样不能用于写入失败事件。
        self.executor.execute.assert_not_called()
        self.store.finish.assert_not_called()

    def test_inconsistent_snapshot_raises_data_error(self):
        """领取后的任务与步骤快照不一致时抛出数据异常，避免按错误状态调度。"""
        snap = self.work.snapshot
        for detail, snapshot in (
            ("缺少任务快照", None),
            ("任务编号", replace(snap, run=replace(snap.run, run_id=18))),
            ("缺少对应步骤", replace(snap, steps=())),
        ):
            with self.subTest(detail=detail):
                self.store.get.return_value = snapshot
                with self.assertRaisesRegex(WorkflowDataError, detail) as caught:
                    self.runner.run_once("A")
                self.assertIn("run_id=17", str(caught.exception))

    def test_wrong_ticket_identity_is_not_a_race(self):
        """票据身份与领取请求不符属于数据异常，不能当成普通的并发竞争。"""
        # 数据库中当前 owner 可能已改变。刚返回给 A 的票据自身却必须写着 A。
        for changed in ({"run_id": 99}, {"step_id": "execute-2"}, {"owner": "B"}):
            with self.subTest(changed=changed):
                self.store.claim.return_value = replace(self.work.ticket, **changed)
                with self.assertRaises(WorkflowDataError):
                    self.runner.run_once("A")

    def test_newer_snapshot_means_the_lease_was_lost(self):
        """快照显示另一名 Worker 已取得更高代次的租约，原持有人应停止分派业务。"""
        current = replace(self.work.step, owner="B", epoch=2)
        self.store.get.return_value = replace(self.work.snapshot, steps=(current,))
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.LEASE_LOST)

    def test_database_fault_is_not_an_empty_queue(self):
        """查询队列遇到数据库故障时必须传播错误，不能把查询失败当作空队列。"""
        self.store.next_step.side_effect = sqlite3.OperationalError("模拟缺表")
        with self.assertRaises(sqlite3.OperationalError):
            self.runner.run_once("A")
        self.store.claim.assert_not_called()
        self.executor.health_check.assert_not_called()

    def test_stop_error_forbids_finish_even_if_process_returned(self):
        """即使已取得业务结果，停止心跳时发生系统故障也不得提交步骤。"""
        with patch.object(DefaultWorkflowRunner, "_process"), \
                patch.object(LeaseHeartbeat, "start"), \
                patch.object(LeaseHeartbeat, "stop", side_effect=LeaseRenewalError("读时钟失败")):
            with self.assertRaises(LeaseRenewalError):
                self.runner.run_once("A")

    def test_cleanup_error_does_not_mask_programming_error(self):
        """处理过程和清理心跳同时出错时，仍能定位原始业务代码异常。"""
        original = TypeError("处理阶段类型错误")
        with patch.object(DefaultWorkflowRunner, "_process", side_effect=original), \
                patch.object(LeaseHeartbeat, "start"), \
                patch.object(LeaseHeartbeat, "stop", side_effect=LeaseRenewalError("续租异常")):
            with self.assertRaises(TypeError) as caught:
                self.runner.run_once("A")
        self.assertIs(caught.exception, original)
        self.assertIn("续租异常", original.__notes__[0])


class WorkerCommandTests(unittest.TestCase):
    def test_missing_key_exits_one_but_empty_queue_exits_zero(self):
        """启动时缺少模型凭据以失败状态退出，正常扫描到空队列则成功退出。"""
        # 复现曾经被误报为空闲的故障。让真正的 Python 子进程给出退出码，绝不继承真实密钥。
        root = Path(self.enterContext(TemporaryDirectory()))
        config = root / "application.toml"
        config.write_text("""
[workflow]
data_root = "data"
[harness]
default_profile = "ds_test"
[harness.profiles.ds_test]
backend = "deepseek_harness"
model = "offline"
request_timeout_seconds = 10
""", encoding="utf-8")
        db = root / "data/workflow.sqlite3"
        prepare_database(db)
        store = SQLiteWorkerStore(db, profile="ds_test")

        def run_command(*args):
            return subprocess.run(
                [sys.executable, "-B", "-m", "agent_workflow.workflow.worker", *args],
                env={"HOME": str(root), "PATH": os.defpath, "AGENT_WORKFLOW_CONFIG": str(config),
                     "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
                text=True, capture_output=True, timeout=10,
            )

        idle = run_command()
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertIn("IDLE", idle.stderr)
        run_id = submit_task(store, "no-key", now=1)
        before = store.get(run_id)
        for args in ((), ("--check",)):
            with self.subTest(args=args):
                result = run_command(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stderr.count("ExecutorUnavailableError"), 1)
                self.assertIn("DEEPSEEK_API_KEY", result.stderr)
                self.assertIn("Traceback (most recent call last)", result.stderr)
                self.assertIn("in raise_if_unhealthy", result.stderr)
                self.assertIn("in _run_command", result.stderr)
                self.assertNotIn("IDLE", result.stderr)
                self.assertEqual(store.get(run_id), before)

    def test_config_and_database_errors_are_reported_once_without_raw_sql(self):
        """配置或数据库故障在命令入口只报告一次，日志中不能泄露原始 SQL。"""
        for failure in (ConfigurationError("请检查配置"), sqlite3.OperationalError("敏感 SQL 内容")):
            with self.subTest(failure=type(failure)), \
                    patch("agent_workflow.workflow.worker.get_settings", side_effect=failure), \
                    self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as messages, \
                    self.assertRaises(SystemExit) as error:
                main([])
            self.assertEqual(error.exception.code, 1)
            self.assertIs(error.exception.__cause__, failure)
            self.assertEqual(len(messages.output), 1)
            self.assertIn(type(failure).__name__, messages.output[0])
            self.assertRegex(messages.output[0], r'worker\.py", line \d+, in _run_command')
            self.assertNotIn("敏感 SQL 内容", messages.output[0])

    def test_database_failure_shows_failing_column_and_caller_without_sql_text(self):
        """数据库缺列时日志保留出错列和调用位置，排查问题无需暴露完整查询语句。"""
        # 真实 SQLite 抛出 no such column，模拟旧版 next_step 查询。日志不能带出 SQL 其他部分。
        def read_queue():
            with closing(sqlite3.connect(":memory:")) as db:
                db.execute("SELECT s.next_retry_at, 'secret-value' FROM (SELECT 1) AS s")

        with patch("agent_workflow.workflow.worker.get_settings", side_effect=read_queue), \
                self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as logs, \
                self.assertRaises(SystemExit):
            main([])
        message, = logs.output
        self.assertIn("in read_queue", message)
        self.assertIn("SQLITE_ERROR", message)
        self.assertIn("no such column: s.next_retry_at", message)
        self.assertNotIn("secret-value", message)

    def test_heartbeat_error_keeps_both_stacks_without_leaking_the_raw_cause(self):
        """心跳异常同时保留子线程和主线程的调用位置，不公开底层敏感异常正文。"""
        # 心跳线程捕获底层异常，stop 在主线程用 raise ... from 重新关联。
        def renew():
            raise sqlite3.OperationalError("private-sql-content")

        def stop():
            try:
                renew()
            except sqlite3.Error as cause:
                raise LeaseRenewalError("心跳续租失败，run_id=17") from cause

        with patch("agent_workflow.workflow.worker.get_settings", side_effect=stop), \
                self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as logs, \
                self.assertRaises(SystemExit) as exited:
            main([])
        message, = logs.output
        self.assertIn("in renew", message)
        self.assertIn("in stop", message)
        self.assertLess(message.index("OperationalError"), message.index("LeaseRenewalError"))
        self.assertIn("run_id=17", message)
        self.assertNotIn("private-sql-content", message)
        self.assertIsInstance(exited.exception.__cause__.__cause__, sqlite3.OperationalError)


class PollingWorkerTests(unittest.TestCase):
    """固定等待信号，无需 sleep。每一轮只运行一次 run_once。"""

    def setUp(self):
        self.runner = create_autospec(WorkflowRunner, instance=True)
        self.worker = PollingWorker(worker_id="A", runner=self.runner, idle_wait_ms=250, error_wait_ms=2000)
        self.stop = Mock(spec=Event)

    def test_only_idle_or_conflict_or_lost_waits(self):
        """轮询仅在空闲、领取冲突或失租后等待，排好重试后立即寻找其他任务。"""
        # 分开断言每种结果。重试时间已写入队列，Worker 应立即寻找其他可做的步骤。
        waiting = {WorkerOutcome.IDLE, WorkerOutcome.CLAIM_CONFLICT, WorkerOutcome.LEASE_LOST}
        for outcome in WorkerOutcome:
            with self.subTest(outcome=outcome):
                self.runner.reset_mock()
                self.stop.reset_mock()
                self.stop.is_set.side_effect = [False, True]
                self.runner.run_once.return_value = outcome
                self.worker.run_forever(self.stop)
                self.runner.run_once.assert_called_once_with("A")
                self.assertEqual(self.stop.wait.call_args_list, [call(0.25)] if outcome in waiting else [])

    def test_invalid_wait_time_or_legacy_return_cannot_spin(self):
        """不合法的等待间隔或旧版布尔返回值应立即报错，防止 Worker 陷入无等待循环。"""
        for value in (0, -1, True, 0.1):
            with self.subTest(value=value), self.assertRaises(ConfigurationError):
                replace(self.worker, error_wait_ms=value)
        for legacy in (True, False, "IDLE", None):
            with self.subTest(legacy=legacy), self.assertRaisesRegex(TypeError, "WorkerOutcome"):
                self.stop.is_set.side_effect = [False, True]
                self.runner.run_once.return_value = legacy
                self.worker.run_forever(self.stop)

    def test_retryable_probe_and_busy_database_back_off_until_stopped(self):
        """探测限流或数据库短暂繁忙时记录原因并按错误间隔退避，等待期间允许停止。"""
        busy = sqlite3.OperationalError("模拟写锁竞争")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        self.stop.is_set.side_effect = [False, False, True]
        self.runner.run_once.side_effect = [ExecutorUnavailableError("HTTP 429", retryable=True), busy]
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING") as logs:
            self.worker.run_forever(self.stop)
        self.assertEqual(len(logs.output), 2)
        for message in logs.output:
            self.assertIn("in run_forever", message)
        self.assertEqual(self.stop.wait.call_args_list, [call(2.0), call(2.0)])

    def test_permanent_failure_is_never_an_idle_loop(self):
        """永久配置错误、数据损坏或代码异常直接向上抛出，不能反复当作空队列等待。"""
        for failure in (ExecutorUnavailableError("HTTP 401"), sqlite3.OperationalError("缺表"),
                        LeaseRenewalError("心跳失败"), WorkflowDataError("任务缺失"), TypeError("代码错误")):
            with self.subTest(failure=type(failure)):
                self.stop.is_set.side_effect = [False, True]
                self.runner.run_once.side_effect = failure
                with self.assertRaises(type(failure)):
                    self.worker.run_forever(self.stop)
                self.stop.wait.assert_not_called()
