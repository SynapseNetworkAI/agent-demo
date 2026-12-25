"""准备测试数据与实际领取分离，验证 Worker 在同一条调度链上处理整个队列。"""

import os
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, create_autospec, patch

from agent_harness.config import SessionConfig, get_settings as harness_settings
from agent_harness.contracts import Answer, Call, Model
from agent_harness.harness import AgentHarness
from agent_harness.session import SessionManager
from agent_workflow.config import get_settings
from agent_workflow.workflow import state
from agent_workflow.workflow.entities import StepStatus, WorkflowStep
from agent_workflow.workflow.executor import EngineAgentExecutor
from agent_workflow.workflow.runner import AgentExecutor
from agent_workflow.workflow.turn_store import ExecutionJournal
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.store import StepResult, WorkerStore
from agent_workflow.workflow.worker import DefaultWorkflowRunner, LeasePolicy, main
from tests.config_fixture import prepare_session_database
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
        # 先放一张更早的卡。即使入口再添加数据，最早入队且可执行的步骤仍应排在前面。
        self.path = Path(self.enterContext(TemporaryDirectory())) / "练习 #1.sqlite3"
        prepare_database(self.path)
        self.store = SQLiteWorkerStore(self.path)
        self.old = submit_task(self.store, "earlier", now=1)
        self.before = self.store.get(self.old)
        self.executor = create_autospec(AgentExecutor, instance=True, spec_set=True)

    def run_python(self, *args: str) -> str:
        root = Path(__file__).resolve().parents[2]
        return subprocess.run(
            [sys.executable, "-B", *args], cwd=root, check=True, timeout=10,
            env={**os.environ, "PYTHONPATH": str(root / "src")},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ).stdout

    def test_database_override_only_changes_the_workflow_store(self):
        # 在真正调度前停下，检查 --database 只影响任务库。
        # 启动阶段无需模型密钥，不能因为仅仅构造 Worker 就开始一轮对话。
        with patch.object(DefaultWorkflowRunner, "run_once", autospec=True) as once, \
                patch.object(AgentHarness, "start_session", autospec=True) as ask:
            main(["--profile", "local_v1", "--database", str(self.path)])
        once.assert_called_once()
        runner = once.call_args.args[0]
        self.assertIsInstance(runner.executor, EngineAgentExecutor)
        harness = runner.executor.harness
        self.assertIsInstance(harness, AgentHarness)
        self.assertEqual(runner.store.path, self.path.resolve())
        self.assertEqual(harness.settings.session.database, harness_settings().session.database)
        self.assertNotEqual(harness.settings.session.database, runner.store.path)
        self.assertEqual(runner.executor.journal.path, runner.store.path)
        self.assertIsNone(runner.executor.workspace)
        ask.assert_not_called()

    def test_add_enqueues_without_overriding_the_oldest_candidate(self):
        # 创建、查询、领取、状态机和 get 全部使用真实 SQLite。
        # 只替换后续尚待手写的两个方法，确保 run_once 确实走到处理和提交。
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="没有产出候选")
        with patch("agent_workflow.workflow.worker.now_ms", return_value=1234), \
                patch.object(DefaultWorkflowRunner, "_process", return_value=result) as process, \
                patch.object(SQLiteWorkerStore, "finish", return_value=True) as finish:
            main(["--profile", "local_v1", "--database", str(self.path), "--add"])
        process.assert_called_once()
        work, = process.call_args.args
        self.assertEqual(work.ticket.run_id, self.old)
        finish.assert_called_once()
        self.assertIs(finish.call_args.args[0], work.ticket)
        self.assertIs(finish.call_args.kwargs["result"], result)

        # 新卡留在队列中。它只有创建事件，不能把它的编号当作本轮领取结果。
        runs = self.store.list_runs(submitted_by="local", status=None, q=None, limit=10, offset=0)
        self.assertEqual(len(runs), 1)
        self.assertIs(runs[0].status, WorkflowState.PENDING)
        self.assertEqual(self.store.get(runs[0].run_id).last_seq, 1)
        snapshot = self.store.get(self.old)
        self.assertIs(snapshot.run.status, WorkflowState.EXECUTING)
        self.assertEqual(snapshot.run.version, 2)
        step, = snapshot.steps
        self.assertIs(step.status, StepStatus.RUNNING)
        self.assertEqual((step.owner, step.epoch, step.turn_id), ("worker-01", 1, None))
        # 更新记录按秒显示，持有人的租约仍然精确到毫秒。
        self.assertEqual(step.updated_at, 1000)
        self.assertEqual(step.lease_until, 1234 + LeasePolicy().ttl_ms)

    def test_default_entry_consumes_the_queue_without_creating_a_task(self):
        # 不加 --add 时，主入口只消费已有队列。wraps 会调用真实状态机。
        with patch("agent_workflow.workflow.worker.get_settings") as settings, \
                patch.object(state, "transition", wraps=state.transition) as transition, \
                patch.object(DefaultWorkflowRunner, "_process", return_value=StepResult(event=None)), \
                patch.object(SQLiteWorkerStore, "finish", return_value=True):
            settings.return_value = replace(get_settings(), database=self.path, default_profile="local_v1")
            main([])
        transition.assert_called_once_with(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=1)
        self.assertIs(self.store.get(self.old).run.status, WorkflowState.EXECUTING)
        self.assertEqual(self.store.list_runs(submitted_by="local", status=None, q=None, limit=10, offset=0), ())

    def test_empty_queue_stays_empty_on_script_and_module_start(self):
        empty = self.path.with_name("empty.sqlite3")
        prepare_database(empty)
        for args in (("src/agent_workflow/workflow/worker.py",), ("-m", "agent_workflow.workflow.worker")):
            with self.subTest(args=args):
                output = self.run_python(*args, "--database", str(empty))
                self.assertIn("没有候选", output)
                self.assertNotIn("创建成功", output)
        self.assertIsNone(SQLiteWorkerStore(empty).next_step(now=1000))

    def test_claim_success_alone_does_not_mean_finish_succeeded(self):
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        with patch.object(DefaultWorkflowRunner, "_process", return_value=StepResult(event=None)), \
                patch.object(self.store, "finish", return_value=False) as finish:
            self.assertIs(runner.run_once("A"), False)
        finish.assert_called_once()
        self.assertIs(self.store.get(self.old).steps[0].status, StepStatus.RUNNING)

    def test_import_does_not_start_worker(self):
        self.assertEqual(self.run_python("-c", "import agent_workflow.workflow.worker"), "")

    def test_missing_executor_cannot_drain_the_queue(self):
        runner = DefaultWorkflowRunner(store=self.store, executor=None, now_ms=lambda: 100)
        with self.assertRaises(ValueError):
            runner.run_once("A")
        self.assertEqual(self.store.get(self.old), self.before)

    def test_expired_snapshot_is_not_dispatched(self):
        # 第三个时间点正好为领取截止时间。模拟断点停留太久，虽有票据也不能继续。
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor,
                                       now_ms=Mock(side_effect=[10, 20, 30_020]))
        self.assertIs(runner.run_once("A"), False)

    def test_claim_returns_the_committed_snapshot(self):
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        work = runner._claim_one("A")
        self.assertEqual(work.snapshot, self.store.get(self.old))
        self.assertIs(work.step.status, StepStatus.RUNNING)
        self.assertEqual(work.ticket.epoch, work.step.epoch)
        self.assertEqual(work.ticket.run_version, work.snapshot.run.version)

    def test_process_error_never_submits_a_success(self):
        # 领取已经提交。处理阶段抛异常时，run_once 不能拿一个空结果去 finish。
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        with patch.object(DefaultWorkflowRunner, "_process", side_effect=TimeoutError), \
                patch.object(self.store, "finish") as finish:
            with self.assertRaises(TimeoutError):
                runner.run_once("A")
        finish.assert_not_called()
        self.assertIs(self.store.get(self.old).steps[0].status, StepStatus.RUNNING)

    def test_engine_turn_can_be_saved_before_workflow_finish(self):
        # 真实领取与真实 SDK 执行，使用两份独立临时库。Workflow 不查询消息表。
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        work = runner._claim_one("A")
        run = work.snapshot.run
        self.assertIsNone(run.external_session_id)
        session_db = self.path.with_name("sessions.sqlite3")
        prepare_session_database(session_db)
        config = SessionConfig(storage="sqlite", database=session_db, auto_save=True)
        settings = harness_settings()
        settings = replace(settings, session=config, context=replace(settings.context, strategy="sliding_window"))
        model = Mock(spec=Model)
        model.meter = None
        model.decide.side_effect = [Call("c1", "read_limit", "{}"), Answer("边界为 20 GiB")]
        tool = Mock(return_value="20 GiB")
        harness = AgentHarness(settings=settings, model=model)
        harness.registry.register("read_limit", tool, description="读取边界", parameters={"type": "object"})
        executor = EngineAgentExecutor(harness=harness, journal=ExecutionJournal(self.path), now_ms=lambda: 100)
        result = executor.execute(run, work.step, prompt="告警边界是多少？")
        updated = self.store.get(self.old)
        external = updated.run.external_session_id
        self.assertTrue(external)
        self.assertNotEqual(external, run.session_id)
        self.assertEqual(updated, replace(work.snapshot, run=replace(run, external_session_id=external)))

        # 从 SDK 自己的库复查一次完整的问答。此时 finish 尚未执行。
        sessions = SessionManager(config)
        with sessions.open(external, require_existing=True) as saved:
            messages = saved.snapshot()
        self.assertEqual(result.answer, "边界为 20 GiB")
        self.assertEqual(model.decide.call_count, 2)
        tool.assert_called_once_with()
        self.assertEqual([m.role for m in messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual([m.call_id for m in messages], [None, "c1", "c1", None])
        self.assertEqual({m.turn_id for m in messages}, {result.turn_id})
        self.assertFalse(sessions.has_saved_turn(run.session_id, result.turn_id))

        # 伪造的轮次不能冒用当前任务的凭据。真实轮次只允许提交一次。
        outcome = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, turn_id=result.turn_id)
        with self.assertRaisesRegex(ValueError, "轮次凭据"):
            self.store.finish(work.ticket, now=101, result=replace(outcome, turn_id="other"))
        self.assertEqual(self.store.get(self.old), updated)
        self.assertTrue(self.store.finish(work.ticket, now=102, result=outcome))
        self.assertFalse(self.store.finish(work.ticket, now=103, result=outcome))
        self.assertEqual(self.store.get(self.old).steps[0].turn_id, result.turn_id)
        with sessions.open(external) as saved:
            self.assertEqual(saved.snapshot(), messages)
