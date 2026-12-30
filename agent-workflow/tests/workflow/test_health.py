"""验证就绪检查不消耗 Agent 尝试。测试使用固定时钟、临时库和离线 HTTP 响应。"""

import os
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, create_autospec, patch

import httpx

from agent_harness_sdk.contracts import AgentClient
from agent_harness_sdk.health import check_model_service
from agent_harness import AgentHarness
from agent_harness.config import get_settings as harness_settings
from agent_workflow.bootstrap import create_executor
from agent_workflow.config import load_settings
from agent_workflow.workflow.domain.errors import ExecutorUnavailableError
from agent_harness_sdk.providers.local import LocalAgentClient
from agent_workflow.workflow.execution.executor import HarnessExecutor
from agent_workflow.workflow.execution.health import HealthMonitor
from agent_workflow.workflow.execution.contracts import AgentExecutor, HealthCheckResult
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from agent_workflow.workflow.worker import main
from tests.config_fixture import prepare_session_database
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task

UP = HealthCheckResult(True, "检查通过")
DOWN = HealthCheckResult(False, "服务暂时不可用")


class ModelProbeTests(unittest.TestCase):
    def setUp(self):
        self.get = self.enterContext(patch("agent_harness_sdk.health.httpx.get"))
        self.enterContext(patch.dict(os.environ, {"PROBE_TEST_KEY": "offline-secret"}))

    def probe(self):
        # 通过实际的执行器把 SDK 探测结果转换为 Worker 的就绪状态。
        client = Mock(spec=AgentClient)
        client.health_check.return_value = check_model_service(
            base_url="https://example.invalid/v1/", api_key_env="PROBE_TEST_KEY", model="demo", timeout=90,
        )
        executor = HarnessExecutor(client=client, journal=Mock(spec=ExecutionJournal), now_ms=lambda: 0)
        return executor.health_check()

    def test_get_only_with_bounded_timeout(self):
        """模型探测只向模型列表发起带超时限制的 GET 请求，不发起对话。"""
        self.get.return_value = httpx.Response(200, json={"data": [{"id": "demo"}]})
        self.assertTrue(self.probe().healthy)
        self.get.assert_called_once_with("https://example.invalid/v1/models",
                                         headers={"Authorization": "Bearer offline-secret"},
                                         timeout=5.0, follow_redirects=False)

    def test_missing_credentials_do_not_send_requests(self):
        """缺少 API 凭据时在本地返回不健康，避免发送无效的网络请求。"""
        os.environ.pop("PROBE_TEST_KEY")
        self.assertFalse(self.probe().healthy)
        self.get.assert_not_called()

    def test_error_responses_and_network_failures_are_safe_to_log(self):
        """鉴权失败、限流和网络异常应区分可重试性，诊断信息不得包含密钥。"""
        for status in (301, 401, 403, 429, 503):
            with self.subTest(status=status):
                self.get.return_value = httpx.Response(status, text="offline-secret")
                result = self.probe()
                self.assertFalse(result.healthy)
                self.assertEqual(result.retryable, status in (429, 503))
                self.assertNotIn("offline-secret", result.message)
        for error in (httpx.ReadTimeout("offline-secret"), httpx.ConnectError("offline-secret")):
            with self.subTest(error=type(error)):
                self.get.side_effect = error
                result = self.probe()
                self.assertFalse(result.healthy)
                self.assertTrue(result.retryable)
                self.assertNotIn("offline-secret", result.message)

    def test_bad_payload_and_unlisted_models_are_rejected(self):
        """模型列表格式异常或找不到配置的模型 ID 时拒绝放行，并给出可用 ID 提示。"""
        for data in (None, {}, {"data": []}, {"data": [{}]}, {"data": [{"id": " "}]}, {"data": "demo"}):
            with self.subTest(data=data):
                self.get.return_value = httpx.Response(200, json=data)
                self.assertFalse(self.probe().healthy)
        self.get.return_value = httpx.Response(200, json={"data": [{"id": "new-alias"}]})
        result = self.probe()
        self.assertFalse(result.healthy)
        self.assertFalse(result.retryable)
        self.assertIn("demo", result.message)
        self.assertIn("new-alias", result.message)

    def test_display_name_mismatch_stops_before_claim(self):
        """把展示名误填为模型 ID 时，在领取前报告配置错误，保留原队列和步骤状态。"""
        # 即使列表接口正常，也不能把展示名、大小写近似的编号当成精确匹配。
        self.get.return_value = httpx.Response(200, json={"data": [
            {"id": "deepseek-flash", "name": "demo"}, {"id": "Demo"}, {"id": "bad\nheader"},
        ]})
        path = Path(self.enterContext(TemporaryDirectory())) / "queue.db"
        prepare_database(path)
        store = SQLiteWorkerStore(path)
        run_id = submit_task(store, "model", now=1)
        before = store.get(run_id)
        executor = create_autospec(AgentExecutor, instance=True)
        executor.health_check.side_effect = self.probe
        runner = DefaultWorkflowRunner(store=store, executor=executor, now_ms=lambda: 100)
        with self.assertRaisesRegex(ExecutorUnavailableError, "deepseek-flash") as raised:
            runner.run_once("A")
        self.assertNotIn("header", str(raised.exception))
        self.assertEqual(store.get(run_id), before)
        executor.execute.assert_not_called()

    def test_cached_failure_keeps_probe_frames_without_request_or_response(self):
        """探测超时命中失败缓存时仍可定位原异常栈，日志不泄露请求凭据。"""
        self.get.side_effect = httpx.ReadTimeout("offline-secret")
        failure = self.probe()
        fake = create_autospec(AgentExecutor, instance=True)
        fake.health_check.return_value = failure
        with patch("agent_workflow.workflow.worker.create_executor", return_value=fake), \
                self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as logs, \
                self.assertRaises(SystemExit):
            main(["--check"])
        message, = logs.output
        self.assertIn("in check_model_service", message)
        self.assertIn("ReadTimeout", message)
        self.assertIn("in raise_if_unhealthy", message)
        self.assertNotIn("offline-secret", message)
        self.assertNotIn("Traceback", repr(failure))


class ExecutorLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.settings = replace(load_settings(), database=self.root / "queue.db")
        self.profile = replace(self.settings.profile("ds_v1"), home_root=self.root / "dsh",
                               workspace_root=self.root / "work")
        self.executor = create_executor(self.settings, self.profile, lambda: 100)

    def test_deepseek_initialize_does_not_start_a_session(self):
        """DeepSeek 初始化只检查本机环境，显式健康检查才探测服务，两者都不创建会话或数据库。"""
        with patch("agent_harness_sdk.providers.deepseek.DeepSeekHarness") as sdk, \
                patch("agent_harness_sdk.providers.deepseek.resolve_bundled_launch_args") as resolve, \
                patch("agent_harness_sdk.providers.deepseek.check_model_service", return_value=UP) as probe, \
                patch.dict(os.environ, {"DEEPSEEK_BASE_URL": "https://example.invalid"}):
            self.executor.initialize()
            resolve.assert_called_once()
            probe.assert_not_called()
            self.assertEqual(self.executor.health_check(), UP)
            probe.assert_called_once_with(base_url="https://example.invalid", api_key_env="DEEPSEEK_API_KEY",
                                          model=self.profile.model, timeout=self.profile.request_timeout_seconds)
            self.executor.close()
            sdk.assert_not_called()
        self.assertEqual(list(self.profile.home_root.iterdir()), [])
        self.assertFalse(self.settings.database.exists())

    def test_local_uses_sdk_config_and_never_calls_model(self):
        """自研执行器使用 SDK 的模型配置检查服务，会话库缺失时不自动建库，也不启动推理。"""
        config = harness_settings()
        session = replace(config.session, database=self.root / "session.db", storage="sqlite", auto_save=True)
        config = replace(config, session=session, model=replace(config.model, provider="deepseek",
                         api_key_env="LOCAL_TEST_KEY", base_url="https://local.invalid", model="custom"))
        executor = HarnessExecutor(client=LocalAgentClient(profile="local_v1", harness=AgentHarness(settings=config)),
                                       journal=ExecutionJournal(self.settings.database), now_ms=lambda: 100)
        with patch("agent_harness_sdk.providers.local.check_model_service", return_value=UP) as probe, \
                patch.object(AgentHarness, "start_session") as start:
            executor.initialize()
            self.assertFalse(executor.health_check().healthy)  # 只报告缺库，不在线建库。
            probe.assert_not_called()
            prepare_session_database(session.database)
            self.assertEqual(executor.health_check(), UP)
            probe.assert_called_once_with(base_url=config.model.base_url, api_key_env="LOCAL_TEST_KEY",
                                          model="custom", timeout=config.model.timeout)
            start.assert_not_called()
            executor.close()
        with self.assertRaises(ValueError):
            replace(executor, journal=ExecutionJournal(session.database)).initialize()

    def test_local_injected_model_never_probes_configured_service(self):
        """注入本地模型后，健康检查不访问另一个配置的远端模型，也不调用模型决策。"""
        # 自研 SDK 可以直接使用调用者传入的离线模型。此时 TOML 中的服务不参与执行。
        config = harness_settings()
        session = replace(config.session, database=self.root / "session.db", storage="sqlite", auto_save=True)
        prepare_session_database(session.database)
        config = replace(config, session=session, model=replace(config.model, provider="openai"))
        executor = HarnessExecutor(client=LocalAgentClient(profile="local_v1", harness=AgentHarness(settings=config)),
                                       journal=ExecutionJournal(self.settings.database), now_ms=lambda: 100)
        with patch("agent_harness_sdk.providers.local.check_model_service") as probe:
            # 尚未实现的 OpenAI 适配器没有可执行的 decide，不能只凭模型列表领取任务。
            self.assertFalse(executor.health_check().healthy)
            model = Mock()
            offline = replace(executor, client=replace(executor.client, harness=AgentHarness(settings=config, model=model)))
            offline.initialize()
            self.assertTrue(offline.health_check().healthy)
            probe.assert_not_called()
            model.decide.assert_not_called()

    def test_disabling_automatic_checks_still_initializes_before_claim(self):
        """关闭自动健康检查仍须在领取任务前初始化执行器，退出时释放资源。"""
        # 某些网关没有模型列表接口。关闭自动探测后，保留启动检查和正常竞争领取。
        prepare_database(self.settings.database)
        settings = replace(self.settings, default_profile=self.profile.name,
                           profiles={self.profile.name: replace(self.profile, health_check_enabled=False)})
        fake = create_autospec(AgentExecutor, instance=True)
        with patch("agent_workflow.workflow.worker.get_settings", return_value=settings), \
                patch("agent_workflow.workflow.worker.create_executor", return_value=fake), \
                patch("agent_workflow.workflow.worker.SQLiteWorkerStore") as store:
            store.return_value.next_step.return_value = Mock(run_id=1, step_id="execute-1")
            store.return_value.claim.return_value = None  # 另一个 Worker 已经领取。
            main([])
            store.return_value.claim.assert_called_once()
            self.assertEqual(fake.method_calls, [call.initialize(), call.close()])

    def test_manual_check_ignores_auto_switch_without_opening_queue(self):
        """显式健康检查不受自动开关影响，失败时输出原因并以非零状态退出，全程不打开队列。"""
        # 即使没有任务库也能单独诊断模型服务。检查结束后进程用退出码表示是否可用。
        settings = replace(self.settings, default_profile=self.profile.name,
                           profiles={self.profile.name: replace(self.profile, health_check_enabled=False)})
        for result in (UP, DOWN):
            fake = create_autospec(AgentExecutor, instance=True)
            fake.health_check.return_value = result
            with self.subTest(result=result), patch("agent_workflow.workflow.worker.get_settings", return_value=settings), \
                    patch("agent_workflow.workflow.worker.create_executor", return_value=fake), \
                    patch("agent_workflow.workflow.worker.SQLiteWorkerStore") as store, redirect_stdout(StringIO()) as out:
                if result.healthy:
                    main(["--check"])
                else:
                    with self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as logs, \
                            self.assertRaises(SystemExit) as exited:
                        main(["--check"])
                    self.assertEqual(exited.exception.code, 1)
                    self.assertIsInstance(exited.exception.__cause__, ExecutorUnavailableError)
                    self.assertIn(result.message, logs.output[0])
                if result.healthy:
                    self.assertIn(result.message, out.getvalue())
                self.assertEqual(fake.method_calls, [call.initialize(), call.health_check(), call.close()])
                store.assert_not_called()

    def test_close_even_when_initialize_or_processing_raises(self):
        """执行器初始化或处理步骤抛错时仍须关闭资源，初始化失败不能继续处理任务。"""
        # 普通启动会真实预检数据库。不要让这个测试依赖开发机的工作流库。
        prepare_database(self.settings.database)
        for failed_method in ("initialize", "run_once"):
            fake = create_autospec(AgentExecutor, instance=True)
            if failed_method == "initialize":
                fake.initialize.side_effect = RuntimeError("初始化失败")
            with self.subTest(failed_method=failed_method), \
                    patch("agent_workflow.workflow.worker.get_settings", return_value=self.settings), \
                    patch("agent_workflow.workflow.worker.create_executor", return_value=fake), \
                    patch.object(DefaultWorkflowRunner, "run_once", side_effect=RuntimeError("执行失败")) as run:
                with self.assertRaises(RuntimeError):
                    main([])
                self.assertEqual(run.called, failed_method == "run_once")
                fake.close.assert_called_once()


class HealthMonitorTests(unittest.TestCase):
    def test_failure_does_not_claim_or_mutate_and_recovers_at_deadline(self):
        """服务不可用期间保持任务未领取，到达复查时间后重新探测，恢复时首次领取代次为一。"""
        path = Path(self.enterContext(TemporaryDirectory())) / "queue.db"
        prepare_database(path)
        store = SQLiteWorkerStore(path)
        run_id = submit_task(store, "health", now=1)
        before = store.get(run_id)
        executor = create_autospec(AgentExecutor, instance=True)
        executor.health_check.side_effect = [DOWN, UP]
        clock = Mock(return_value=10.0)
        monitor = HealthMonitor(interval=60, clock=clock)
        runner = DefaultWorkflowRunner(store=store, executor=executor, now_ms=lambda: 100, health=monitor)
        # 首次失败与命中失败缓存都必须暴露相同原因，不允许返回 IDLE。
        for now in (10.0, 69.999):
            clock.return_value = now
            with self.assertRaisesRegex(ExecutorUnavailableError, DOWN.message):
                runner.run_once("A")
        self.assertEqual(store.get(run_id), before)
        executor.execute.assert_not_called()
        executor.health_check.assert_called_once()
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))
        clock.return_value = 70.0
        work = runner._claim_one("B")
        self.assertEqual((work.ticket.owner, work.ticket.epoch), ("B", 1))
        self.assertEqual(executor.health_check.call_count, 2)

    def test_success_is_cached_for_one_executor_and_can_be_disabled(self):
        """健康检查缓存只属于当前执行器，切换实例需要重新探测，关闭检查则跳过探测。"""
        clock = Mock(return_value=0.0)
        monitor = HealthMonitor(interval=30, clock=clock)
        first = create_autospec(AgentExecutor, instance=True)
        first.health_check.return_value = UP
        self.assertIsNone(monitor.ensure_ready(first))
        clock.return_value = 29.99
        self.assertIsNone(monitor.ensure_ready(first))
        first.health_check.assert_called_once()
        second = create_autospec(AgentExecutor, instance=True)
        second.health_check.return_value = UP
        self.assertIsNone(monitor.ensure_ready(second))
        second.health_check.assert_called_once()
        second.reset_mock()
        self.assertIsNone(HealthMonitor(enabled=False).ensure_ready(second))
        second.health_check.assert_not_called()
