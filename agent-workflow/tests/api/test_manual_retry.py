"""真实 SQLite 与 FastAPI。测试重试授权、重复提交、竞争和下一轮实际登记。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import create_autospec

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from agent_workflow.workflow.domain.errors import ExecutorUnavailableError
from agent_workflow.workflow.execution.contracts import AgentExecutor, HealthCheckResult
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from tests.workflow.test_execution_journal import JournalFixture


class ManualRetryTests(JournalFixture):
    def setUp(self):
        super().setUp()
        previous = app.dependency_overrides
        self.addCleanup(setattr, app, "dependency_overrides", previous)
        app.dependency_overrides = {database_path: lambda: self.path, local_actor: lambda: "tester"}
        self.http = self.enterContext(TestClient(app))
        self.path_url = f"/api/tasks/{self.run_id}"
        self.command = {"expected_version": 3, "request_id": "manual-1"}

    def record_sdk_failure(self, *, unknown=False):
        self.invocation = self.begin()
        failure = AttemptFailure(
            status=AttemptStatus.UNKNOWN if unknown else AttemptStatus.FAILED,
            error_code=AttemptErrorCode.TIMEOUT if unknown else AttemptErrorCode.SDK_REJECTED,
            error_message="等待超时" if unknown else "HTTP 400，模型 ID 不受支持",
        )
        self.assertTrue(self.journal.record_failure(self.ticket, self.invocation, failure, clock=lambda: 4_000))

    def retry(self, **updates):
        return self.http.post(self.path_url + "/retry", json=self.command | updates)

    def block_preparation(self, ticket, now):
        # 对应 AG-2。Worker 在进入 SDK 之前就取不到仓库，只有步骤和时间线，没有模型调用。
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="Git fetch 失败（128）")
        self.assertTrue(self.store.finish(ticket, now=now, result=result))

    def test_workspace_failure_requeues_without_inventing_a_model_attempt(self):
        """Git 准备阶段失败后重试原步骤，保留错误记录，首次真正调用 SDK 时才登记第一次尝试。"""
        self.block_preparation(self.ticket, 4_000)
        detail = self.http.get(self.path_url).json()
        self.assertEqual(detail["allowed_actions"], ["RETRY"])
        self.assertEqual(self.retry(expected_version=2).status_code, 409)
        accepted = self.retry()
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(self.retry().json(), accepted.json())
        self.assertEqual(self.retry(request_id="second-click").status_code, 409)
        queued = self.store.get(self.run_id)
        step, = queued.steps
        self.assertEqual((queued.run.status, queued.run.version, queued.run.session_id, queued.run.retries_left),
                         ("EXECUTING", 4, self.snapshot.run.session_id, self.snapshot.run.retries_left))
        self.assertEqual((step.step_id, step.status, step.epoch, step.error, step.next_retry_at),
                         ("execute-1", "PENDING", 1, None, None))
        self.assertIsNone(self.journal.latest(self.run_id, step.step_id))
        events = self.store.events(self.run_id, after_seq=2, limit=10)
        self.assertEqual([e.event_type for e in events], ["EXECUTION_BLOCKED", "MANUAL_RETRY"])
        self.assertIn("Git fetch", events[0].detail)
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])

        # 下一代仍走普通的领取路径。虽然已是第 2 次领取，这才是第 1 次实际调用。
        self.assertEqual(self.store.next_step(now=9_000), step)
        ticket = self.store.claim(self.run_id, step.step_id, "B", now=9_000, ttl=8_000)
        self.assertEqual(ticket.epoch, 2)
        current = self.store.get(self.run_id)
        self.journal.begin(current.run, current.steps[0], "sdk-B", "继续开发", lambda: 10_000)
        self.assertEqual(self.journal.latest(self.run_id, step.step_id).attempt_no, 1)
        self.assertEqual(self.retry().json(), accepted.json())
        self.assertEqual(self.store.get(self.run_id), current)

    def test_workspace_failure_after_previous_authorized_retry_keeps_original_attempt(self):
        """人工重试后再次卡在工作区准备阶段，重新排队不能改写先前的调用证据。"""
        self.record_sdk_failure()
        self.assertEqual(self.retry().status_code, 202)
        first = self.journal.latest(self.run_id, self.step.step_id)
        ticket = self.store.claim(self.run_id, self.step.step_id, "B", now=9_000, ttl=8_000)
        self.block_preparation(ticket, 10_000)
        self.assertEqual(self.retry(expected_version=6, request_id="prepare-again").status_code, 202)
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id), first)

    def test_workspace_retry_never_replays_paused_work(self):
        """已暂停且结果不明的任务不能借工作区重试入口再次执行。"""
        self.assertTrue(self.store.finish(self.ticket, now=4_000,
                                         result=StepResult(event=None, error="结果不确定，待核对")))
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        self.assertEqual(self.retry().status_code, 409)

    def test_blocked_after_model_success_cannot_retry_even_if_no_candidate(self):
        """模型已成功返回但缺少 Git 候选时，不能按调用前准备失败重新发送任务。"""
        self.complete(self.begin())
        self.block_preparation(self.ticket, 5_000)
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        self.assertEqual(self.retry().status_code, 409)

    def test_concurrent_workspace_retry_only_enqueues_once(self):
        """两个请求同时重试工作区故障时只有一个生效，不能生成虚假的模型调用记录。"""
        self.block_preparation(self.ticket, 4_000)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.retry, request_id=f"retry-{n}") for n in range(2)]
            self.assertEqual(sorted(job.result().status_code for job in jobs), [202, 409])
        self.assertEqual(len(self.store.events(self.run_id, after_seq=3, limit=10)), 1)
        self.assertIsNone(self.journal.latest(self.run_id, self.step.step_id))

    def test_requeue_preserves_original_evidence_and_next_claim_counts_once(self):
        """明确拒绝后人工重试保留原错误，新尝试只在再次领取并登记时产生，重复请求不重复计数。"""
        self.record_sdk_failure()
        detail = self.http.get(self.path_url).json()
        self.assertEqual(detail["allowed_actions"], ["RETRY"])
        self.assertEqual(self.http.get("/api/tasks").json()["items"][0]["error"], detail["error"])
        before = self.store.get(self.run_id)
        accepted = self.retry()
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.json()["version"], 4)
        queued = self.store.get(self.run_id)
        self.assertEqual((queued.run.status, queued.run.session_id, queued.run.retries_left),
                         ("EXECUTING", before.run.session_id, before.run.retries_left))
        step, = queued.steps
        self.assertEqual((step.status, step.epoch, step.error, step.next_retry_at), ("PENDING", 1, None, None))
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        prior = self.journal.latest(self.run_id, step.step_id)
        self.assertEqual((prior.status, prior.attempt_no, prior.error_message), ("FAILED", 1, detail["error"]))
        self.assertEqual(self.store.events(self.run_id, after_seq=3, limit=1)[0].event_type, "MANUAL_RETRY")
        # 手动确认不会亲自调用 SDK。下一次仍由 Worker 竞争领取、begin 登记。
        self.store.claim(self.run_id, step.step_id, "B", now=9_000, ttl=8_000)
        work = self.store.get(self.run_id)
        self.journal.begin(work.run, work.steps[0], "sdk-B", "查磁盘", lambda: 10_000)
        attempt = self.journal.latest(self.run_id, step.step_id)
        self.assertEqual((attempt.attempt_no, attempt.epoch), (2, 2))
        self.assertNotEqual(attempt.invocation_id, self.invocation)
        # 网络回执丢失后重发旧命令，返回原回执，不能再次入队或把运行中的步骤退回去。
        self.assertEqual(self.retry().json(), accepted.json())
        self.assertEqual(self.store.get(self.run_id), work)
        self.assertEqual(self.retry(expected_version=5).status_code, 409)

    def test_retry_requires_fresh_model_check_before_claim(self):
        """人工修正配置后仍要重新检查模型，检查失败保持待领取状态且不消耗下一次尝试。"""
        self.record_sdk_failure()
        self.assertEqual(self.retry().status_code, 202)
        before = self.store.get(self.run_id)
        executor = create_autospec(AgentExecutor, instance=True)
        executor.health_check.side_effect = [HealthCheckResult(True, "旧缓存"),
                                             HealthCheckResult(False, "模型不匹配")]
        runner = DefaultWorkflowRunner(store=self.store, executor=executor, now_ms=lambda: 9_000)
        runner.health.ensure_ready(executor)
        with self.assertRaisesRegex(ExecutorUnavailableError, "模型不匹配"):
            runner.run_once("B")
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertEqual(self.journal.latest(self.run_id, "execute-1").attempt_no, 1)
        executor.execute.assert_not_called()

    def test_concurrent_commands_create_one_event(self):
        """两个不同请求并发重试同一失败任务，只有一个成功并且只追加一条重试事件。"""
        self.record_sdk_failure()
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.retry, request_id=f"button-{n}") for n in range(2)]
            self.assertEqual(sorted(job.result().status_code for job in jobs), [202, 409])
        self.assertEqual(len(self.store.events(self.run_id, after_seq=3, limit=10)), 1)

    def test_stale_snapshot_forged_actor_and_budget_exhaustion(self):
        """版本过期、伪造重试权限、无权访问或耗尽次数时拒绝重试，队列不产生新候选。"""
        self.record_sdk_failure()
        self.assertEqual(self.retry(expected_version=2).status_code, 409)
        self.assertEqual(self.retry(retryable=True).status_code, 422)
        app.dependency_overrides[local_actor] = lambda: "other"
        self.assertEqual(self.retry().status_code, 404)
        app.dependency_overrides[local_actor] = lambda: "tester"
        with self.db:
            self.db.execute("UPDATE workflow_steps SET max_attempts=1")
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        self.assertEqual(self.retry().status_code, 409)
        self.assertIsNone(self.store.next_step(now=99999))

    def test_unknown_and_active_attempts_cannot_be_replayed(self):
        """正在运行或执行结果未知的尝试均不允许人工重发，保留原有未知状态。"""
        self.assertEqual(self.retry(expected_version=2).status_code, 409)
        self.record_sdk_failure(unknown=True)
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        self.assertEqual(self.retry().status_code, 409)
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id).status, "UNKNOWN")

    def test_event_failure_rolls_back_release_and_authorization(self):
        """记录重试事件失败时，步骤重新排队和允许再次执行的授权必须一起回滚。"""
        self.record_sdk_failure()
        before = self.store.get(self.run_id)
        self.db.execute("""CREATE TRIGGER reject_retry BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, 'event rejected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.retry()
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertFalse(self.journal.latest(self.run_id, self.step.step_id).retryable)
