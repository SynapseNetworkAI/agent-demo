"""真实 SQLite 与 FastAPI。测试重试授权、重复提交、竞争和下一轮实际登记。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import create_autospec

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.workflow.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from agent_workflow.workflow.errors import ExecutorUnavailableError
from agent_workflow.workflow.runner import AgentExecutor, HealthCheckResult
from agent_workflow.workflow.worker import DefaultWorkflowRunner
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

    def fail(self, *, unknown=False):
        self.invocation = self.begin()
        failure = AttemptFailure(
            status=AttemptStatus.UNKNOWN if unknown else AttemptStatus.FAILED,
            error_code=AttemptErrorCode.TIMEOUT if unknown else AttemptErrorCode.SDK_REJECTED,
            error_message="等待超时" if unknown else "HTTP 400，模型 ID 不受支持",
        )
        self.assertTrue(self.journal.record_failure(self.ticket, self.invocation, failure, clock=lambda: 4_000))

    def retry(self, **updates):
        return self.http.post(self.path_url + "/retry", json=self.command | updates)

    def test_requeue_preserves_original_evidence_and_next_claim_counts_once(self):
        self.fail()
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
        self.fail()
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
        self.fail()
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.retry, request_id=f"button-{n}") for n in range(2)]
            self.assertEqual(sorted(job.result().status_code for job in jobs), [202, 409])
        self.assertEqual(len(self.store.events(self.run_id, after_seq=3, limit=10)), 1)

    def test_stale_snapshot_forged_actor_and_budget_exhaustion(self):
        self.fail()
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
        self.assertEqual(self.retry(expected_version=2).status_code, 409)
        self.fail(unknown=True)
        self.assertEqual(self.http.get(self.path_url).json()["allowed_actions"], [])
        self.assertEqual(self.retry().status_code, 409)
        self.assertEqual(self.journal.latest(self.run_id, self.step.step_id).status, "UNKNOWN")

    def test_event_failure_rolls_back_release_and_authorization(self):
        self.fail()
        before = self.store.get(self.run_id)
        self.db.execute("""CREATE TRIGGER reject_retry BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, 'event rejected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.retry()
        self.assertEqual(self.store.get(self.run_id), before)
        self.assertFalse(self.journal.latest(self.run_id, self.step.step_id).retryable)
