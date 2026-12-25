"""单步调度的提前返回，以及从 main 提交任务到状态机、SQLite 和时间线的完整领取。"""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, create_autospec, patch

from agent_core.workflow import state
from agent_core.workflow.entities import StepStatus, WorkflowStep
from agent_core.workflow.runner import AgentExecutor
from agent_core.workflow.sqlite_worker import SQLiteWorkerStore
from agent_core.workflow.state import WorkflowEvent, WorkflowState
from agent_core.workflow.store import WorkerStore
from agent_core.workflow.worker import DefaultWorkflowRunner, LeasePolicy, main
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class WorkerTests(unittest.TestCase):
    def setUp(self):
        # 把时钟固定在查询和领取两个时刻，测试不用等待，也能发现误用旧时间的情况。
        self.store = create_autospec(WorkerStore, instance=True, spec_set=True)
        self.executor = create_autospec(AgentExecutor, instance=True, spec_set=True)
        self.runner = DefaultWorkflowRunner(
            store=self.store, executor=self.executor, now_ms=Mock(side_effect=[100, 120]),
            policy=LeasePolicy(ttl_ms=5000, renew_interval_ms=1000),
        )

    def test_empty_queue_stops_before_claim(self):
        self.store.next_step.return_value = None
        self.assertIs(self.runner.run_once("A"), False)
        # 精确比较调用列表，同时排除 claim、get 和 finish。
        self.assertEqual(self.store.method_calls, [call.next_step(now=100)])
        self.executor.execute.assert_not_called()

    def test_lost_claim_does_not_execute_or_commit(self):
        # 模拟 A 看到旧快照后，B 先领走该步骤。即使查到了编号也没有执行权。
        self.store.next_step.return_value = Mock(spec=WorkflowStep, run_id=17, step_id="execute-1")
        self.store.claim.return_value = None
        self.assertIs(self.runner.run_once("A"), False)
        self.assertEqual(self.store.method_calls, [
            call.next_step(now=100),
            call.claim(17, "execute-1", "A", now=120, ttl=5000),
        ])
        self.executor.execute.assert_not_called()


class WorkerEntryTests(unittest.TestCase):
    def setUp(self):
        # 交给 main 的是真实 SQLite 库。先放一张更早的卡，验证入口不会抢走别人的任务。
        self.path = Path(self.enterContext(TemporaryDirectory())) / "练习 #1.sqlite3"
        prepare_database(self.path)
        self.store = SQLiteWorkerStore(self.path)
        self.old = submit_task(self.store, "earlier", now=1)
        self.before = self.store.get(self.old)

    def run_python(self, *args: str) -> str:
        root = Path(__file__).resolve().parents[2]
        return subprocess.run(
            [sys.executable, "-B", *args], cwd=root, check=True, timeout=10,
            env={**os.environ, "PYTHONPATH": str(root / "src")},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ).stdout

    def test_script_creates_and_claims_only_its_new_task(self):
        output = self.run_python("src/agent_core/workflow/worker.py", "--database", str(self.path))
        self.assertEqual(output.count("next_step 查询候选"), 1)
        self.assertIn("SUBMITTED → CLAIMED", output)
        self.assertEqual(self.store.get(self.old), self.before)
        runs = self.store.list_runs(submitted_by="local", status=None, q=None, limit=10, offset=0)
        self.assertEqual(len(runs), 1)
        snapshot = self.store.get(runs[0].run_id)
        self.assertIs(snapshot.run.status, WorkflowState.EXECUTING)
        self.assertEqual(snapshot.run.version, 2)
        step, = snapshot.steps
        self.assertIs(step.status, StepStatus.RUNNING)
        self.assertEqual((step.owner, step.epoch, step.turn_id), ("worker-01", 1, None))

    def test_default_entry_really_calls_transition(self):
        # 只替换配置路径。wraps 记录实参，同时执行真正的状态机，验证首次领取只触发一次。
        with patch("agent_core.workflow.worker.get_settings") as settings, \
                patch.object(state, "transition", wraps=state.transition) as transition:
            settings.return_value.session.storage = "sqlite"
            settings.return_value.session.database = self.path
            main([])
        transition.assert_called_once_with(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=1)
        self.assertEqual(self.store.get(self.old), self.before)

    def test_module_creates_a_new_task_on_each_start(self):
        for _ in range(2):
            self.run_python("-m", "agent_core.workflow.worker", "--database", str(self.path))
        runs = self.store.list_runs(submitted_by="local", status=WorkflowState.EXECUTING,
                                    q=None, limit=10, offset=0)
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.store.get(self.old), self.before)

    def test_import_does_not_start_worker(self):
        self.assertEqual(self.run_python("-c", "import agent_core.workflow.worker"), "")

    def test_missing_executor_cannot_drain_the_queue(self):
        runner = DefaultWorkflowRunner(store=self.store, executor=None, now_ms=lambda: 100)
        with self.assertRaises(ValueError):
            runner.run_once("A")
        self.assertEqual(self.store.get(self.old), self.before)

    def test_expired_snapshot_is_not_dispatched(self):
        # 第三个时间点正好为领取截止时间。模拟断点停留太久，虽有票据也不能继续。
        runner = DefaultWorkflowRunner(store=self.store, executor=None,
                                       now_ms=Mock(side_effect=[10, 20, 30_020]))
        self.assertIs(runner.run_once("A", claim_only=True), False)

    def test_claim_returns_the_committed_snapshot(self):
        runner = DefaultWorkflowRunner(store=self.store, executor=None, now_ms=lambda: 100)
        work = runner._claim_one("A")
        self.assertEqual(work.snapshot, self.store.get(self.old))
        self.assertIs(work.step.status, StepStatus.RUNNING)
        self.assertEqual(work.ticket.epoch, work.step.epoch)
        self.assertEqual(work.ticket.run_version, work.snapshot.run.version)
