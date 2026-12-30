"""验证 Worker 的启动方式，以及单次调度只消费一个已提交步骤。"""

import os
import runpy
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
from agent_workflow.adapters.workspace import WorkspaceManager, git
from agent_workflow.config import get_settings
from agent_workflow.workflow.domain import state
from agent_workflow.workflow.domain.entities import StepStatus, WorkflowStep
from agent_harness_sdk.providers.local import LocalAgentClient
from agent_workflow.workflow.execution.executor import HarnessExecutor
from agent_workflow.workflow.execution.contracts import AgentExecutor, HealthCheckResult, WorkerOutcome
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import StepResult, WorkerStore
from agent_workflow.workflow.scheduling.heartbeat import LeasePolicy
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from agent_workflow.workflow.worker import main
from tests.config_fixture import prepare_session_database
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class WorkerTests(unittest.TestCase):
    def setUp(self):
        # 把时钟固定在查询和领取两个时刻，测试不用等待，也能发现误用旧时间的情况。
        self.store = create_autospec(WorkerStore, instance=True, spec_set=True)
        self.executor = create_autospec(AgentExecutor, instance=True, spec_set=True)
        self.executor.health_check.return_value = HealthCheckResult(True, "离线就绪")
        self.runner = DefaultWorkflowRunner(
            store=self.store, executor=self.executor, now_ms=Mock(side_effect=[100, 120]),
            policy=LeasePolicy(ttl_ms=5000, renew_interval_ms=1000),
        )

    def test_empty_queue_stops_before_claim(self):
        """队列为空时只查询候选，跳过领取、模型探测和业务执行。"""
        self.store.next_step.return_value = None
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.IDLE)
        # 精确比较调用列表，同时排除 claim、get 和 finish。
        self.assertEqual(self.store.method_calls, [call.next_step(now=100)])
        self.executor.health_check.assert_not_called()
        self.executor.execute.assert_not_called()

    def test_lost_claim_does_not_execute_or_commit(self):
        """其他 Worker 抢先领取同一步骤时返回领取冲突，不能继续执行或提交结果。"""
        # 模拟 A 看到旧快照后，B 先领走该步骤。即使查到了编号也没有执行权。
        self.store.next_step.return_value = Mock(spec=WorkflowStep, run_id=17, step_id="execute-1")
        self.store.claim.return_value = None
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.CLAIM_CONFLICT)
        self.assertEqual(self.store.method_calls, [
            call.next_step(now=100),
            call.claim(17, "execute-1", "A", now=120, ttl=5000),
        ])
        self.executor.execute.assert_not_called()


class WorkerEntryTests(unittest.TestCase):
    def setUp(self):
        # 先准备一张已提交的卡，Worker 自身不负责入队。
        self.path = Path(self.enterContext(TemporaryDirectory())) / "练习 #1.sqlite3"
        prepare_database(self.path)
        self.store = SQLiteWorkerStore(self.path)
        self.old = submit_task(self.store, "earlier", now=1)
        self.before = self.store.get(self.old)
        self.executor = create_autospec(AgentExecutor, instance=True, spec_set=True)
        self.executor.health_check.return_value = HealthCheckResult(True, "离线就绪")

    def run_python(self, *args: str) -> str:
        root = Path(__file__).resolve().parents[2]
        return subprocess.run(
            [sys.executable, "-B", *args], cwd=root, check=True, timeout=10,
            env={**os.environ, "HOME": str(self.path.parent), "PYTHONPATH": str(root / "src")},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ).stdout

    def test_direct_script_defaults_to_watch_and_honors_explicit_checks(self):
        """直接运行脚本默认轮询，显式检查数据库时只执行检查，不能消耗已有任务。"""
        # 以 PyCharm 脚本方式加载真实入口，拦截轮询和单步执行，不接触开发队列。
        script = Path(__file__).resolve().parents[2] / "src/agent_workflow/workflow/worker.py"
        settings = replace(get_settings(), database=self.path)
        self.enterContext(patch("agent_workflow.config.get_settings", return_value=settings))
        factory = self.enterContext(patch("agent_workflow.bootstrap.create_executor", return_value=self.executor))
        loop = self.enterContext(patch("agent_workflow.workflow.scheduling.polling.PollingWorker.run_forever"))
        once = self.enterContext(patch.object(DefaultWorkflowRunner, "run_once"))
        self.enterContext(patch("logging.basicConfig"))
        with patch.object(sys, "argv", [str(script)]):
            runpy.run_path(str(script), run_name="__main__")
        loop.assert_called_once()
        self.executor.close.assert_called_once()

        # 显式诊断参数优先，不能因为默认轮询而初始化 SDK 或启动第二次循环。
        with patch.object(sys, "argv", [str(script), "--check-db"]), patch("builtins.print") as output:
            runpy.run_path(str(script), run_name="__main__")
        output.assert_called_once()
        self.assertIn("数据库检查通过", output.call_args.args[0])
        factory.assert_called_once()
        loop.assert_called_once()
        once.assert_not_called()
        self.assertEqual(self.store.get(self.old), self.before)

    def test_database_override_only_changes_the_workflow_store(self):
        """临时覆盖数据库路径时工作流和执行日志指向同一新库，自研 Harness 仍使用自己的会话库。"""
        # 在真正调度前停下，检查 --database 只影响任务库。
        # 启动阶段无需模型密钥，不能因为仅仅构造 Worker 就开始一轮对话。
        with patch.object(DefaultWorkflowRunner, "run_once", autospec=True, return_value=WorkerOutcome.IDLE) as once, \
                patch.object(AgentHarness, "start_session", autospec=True) as ask:
            main(["--profile", "local_v1", "--database", str(self.path)])
        once.assert_called_once()
        runner = once.call_args.args[0]
        self.assertIsInstance(runner.executor, HarnessExecutor)
        harness = runner.executor.client.harness
        self.assertIsInstance(harness, AgentHarness)
        self.assertEqual(runner.store.path, self.path.resolve())
        self.assertEqual(harness.settings.session.database, harness_settings().session.database)
        self.assertNotEqual(harness.settings.session.database, runner.store.path)
        self.assertEqual(runner.executor.journal.path, runner.store.path)
        self.assertIsNone(runner.executor.workspace)
        ask.assert_not_called()

    def test_removed_add_option_is_rejected_before_scheduling(self):
        """使用已移除的添加任务参数时启动即报错，已有任务保持原状态。"""
        # 旧 PyCharm 参数应明确报错，避免有人误以为创建了新任务，却执行了队列中的旧任务。
        with patch("sys.stderr"), self.assertRaises(SystemExit) as error:
            main(["--profile", "local_v1", "--database", str(self.path), "--add"])
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(self.store.get(self.old), self.before)

    def test_default_entry_consumes_only_the_oldest_existing_task(self):
        """单步启动只处理队列中最早的已有任务，保留外部会话与轮次，不改动较新任务。"""
        # 两张任务已在队列中。仅用离线模型代替网络，真实执行领取、SDK、状态机和 finish。
        newer = submit_task(self.store, "later", now=2000)
        queued = self.store.get(newer)
        session_db = self.path.with_name("sessions.sqlite3")
        prepare_session_database(session_db)
        config = SessionConfig(storage="sqlite", database=session_db, auto_save=True)
        model = Mock(spec=Model)
        model.meter = None
        model.decide.return_value = Answer("已分析")
        harness = AgentHarness(settings=replace(harness_settings(), session=config), model=model)
        # --database 不改变 Git 缓存和归档的路径。用临时根目录和本地仓库隔离所有写入。
        root = self.path.parent.resolve()
        remote = root / "origin"
        remote.mkdir()
        git(remote, "init", "-b", "main")
        git(remote, "commit", "--allow-empty", "-m", "base")
        self.enterContext(patch.object(WorkspaceManager, "remote", return_value=str(remote)))
        settings = replace(get_settings(), database=self.path, data_root=root, default_profile="local_v1")
        with patch("agent_workflow.workflow.worker.get_settings", return_value=settings), \
                patch("agent_harness.AgentHarness", return_value=harness), \
                patch.object(state, "transition", wraps=state.transition) as transition:
            main([])

        # 只有回答、没有 Git 候选，执行记录应保存，工单进入 BLOCKED。第二张卡仍待执行。
        model.decide.assert_called_once()
        self.assertEqual(transition.call_args_list, [
            call(WorkflowState.PENDING, WorkflowEvent.CLAIMED, retries_left=1),
            call(WorkflowState.EXECUTING, WorkflowEvent.EXECUTION_BLOCKED, retries_left=1),
        ])
        snapshot = self.store.get(self.old)
        self.assertIs(snapshot.run.status, WorkflowState.BLOCKED)
        self.assertTrue(snapshot.run.external_session_id)
        self.assertTrue(snapshot.steps[0].turn_id)
        self.assertEqual(self.store.get(newer), queued)
        self.assertEqual(self.store.list_cards(submitted_by="local", status=None, q=None, limit=10, offset=0), ())

    def test_empty_queue_stays_empty_on_script_and_module_start(self):
        """空库通过脚本或模块启动时都不能自动创建调试任务。"""
        empty = self.path.with_name("empty.sqlite3")
        prepare_database(empty)
        for args in (("src/agent_workflow/workflow/worker.py",), ("-m", "agent_workflow.workflow.worker")):
            with self.subTest(args=args):
                output = self.run_python(*args, "--database", str(empty))
                self.assertIn("没有候选", output)
                self.assertNotIn("创建成功", output)
        self.assertIsNone(SQLiteWorkerStore(empty).next_step(now=1000))

    def test_claim_success_alone_does_not_mean_finish_succeeded(self):
        """领取成功后若提交结果被拒，返回租约已丢失，步骤不能被误报为完成。"""
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        with patch.object(DefaultWorkflowRunner, "_process", return_value=StepResult(event=None)), \
                patch.object(self.store, "finish", return_value=False) as finish:
            self.assertIs(runner.run_once("A"), WorkerOutcome.LEASE_LOST)
        finish.assert_called_once()
        self.assertIs(self.store.get(self.old).steps[0].status, StepStatus.RUNNING)

    def test_import_does_not_start_worker(self):
        """其他模块导入 Worker 时不能启动轮询或产生运行输出。"""
        self.assertEqual(self.run_python("-c", "import agent_workflow.workflow.worker"), "")

    def test_missing_executor_cannot_drain_the_queue(self):
        """执行器未配置时拒绝启动处理，队列里的原任务仍可供正确配置的 Worker 领取。"""
        runner = DefaultWorkflowRunner(store=self.store, executor=None, now_ms=lambda: 100)
        with self.assertRaises(ValueError):
            runner.run_once("A")
        self.assertEqual(self.store.get(self.old), self.before)

    def test_expired_snapshot_is_not_dispatched(self):
        """准备分派时若领取快照已过期，直接报告租约丢失，避免旧持有人运行任务。"""
        # 第三个时间点正好为领取截止时间。模拟断点停留太久，虽有票据也不能继续。
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor,
                                       now_ms=Mock(side_effect=[10, 20, 30_020]))
        self.assertIs(runner.run_once("A"), WorkerOutcome.LEASE_LOST)

    def test_claim_returns_the_committed_snapshot(self):
        """领取返回已提交的运行中快照，票据上的代次和版本要与数据库一致。"""
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        work = runner._claim_one("A")
        self.assertEqual(work.snapshot, self.store.get(self.old))
        self.assertIs(work.step.status, StepStatus.RUNNING)
        self.assertEqual(work.ticket.epoch, work.step.epoch)
        self.assertEqual(work.ticket.run_version, work.snapshot.run.version)

    def test_process_error_never_submits_a_success(self):
        """业务处理抛出未处理的超时异常时向上传播，不调用完成接口伪造成功。"""
        # 领取已经提交。处理阶段抛异常时，run_once 不能拿一个空结果去 finish。
        runner = DefaultWorkflowRunner(store=self.store, executor=self.executor, now_ms=lambda: 100)
        with patch.object(DefaultWorkflowRunner, "_process", side_effect=TimeoutError), \
                patch.object(self.store, "finish") as finish:
            with self.assertRaises(TimeoutError):
                runner.run_once("A")
        finish.assert_not_called()
        self.assertIs(self.store.get(self.old).steps[0].status, StepStatus.RUNNING)

    def test_engine_turn_can_be_saved_before_workflow_finish(self):
        """引擎可先保存包含工具往返的完整轮次，工作流只接受真实轮次凭据且只能完成一次。"""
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
        executor = HarnessExecutor(client=LocalAgentClient(profile="local_v1", harness=harness), journal=ExecutionJournal(self.path), now_ms=lambda: 100)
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
