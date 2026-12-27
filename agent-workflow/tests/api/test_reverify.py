"""原候选重验。HTTP 权限、并发重放、Worker 租约和交付前置条件在同一临时库中核实。"""
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from uuid import uuid4

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.workflow.domain.entities import CheckResult, StepKind, Verdict, VerificationReport
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from tests.reverify_board_task import prepare
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class ReverifyTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "tests.sqlite3"
        prepare_database(path)
        self.worker = SQLiteWorkerStore(path, supported_kinds=tuple(StepKind))
        self.rid = submit_task(self.worker, "task", now=1000)
        self.url = f"/api/tasks/{self.rid}"
        self.addCleanup(setattr, app, "dependency_overrides", app.dependency_overrides)
        app.dependency_overrides = {database_path: lambda: path, local_actor: lambda: "tester"}
        self.http = self.enterContext(TestClient(app))

    def command(self, legacy=False):
        prepare(self.worker, self.rid, legacy=legacy)
        detail = self.http.get(self.url).json()
        self.assertEqual(detail["allowed_actions"], ["REVERIFY"])
        self.assertEqual(detail["base_sha"], "a" * 40)
        self.assertEqual(detail["candidate_sha"], "c" * 40)
        self.assertNotIn("internal", str(detail))
        return dict(request_id="once", expected_version=detail["version"],
                    candidate_sha=detail["candidate_sha"], report_id=detail["report"]["report_id"])

    def post(self, command):
        return self.http.post(self.url + "/reverify", json=command)

    def test_inconclusive_then_verified_uses_same_candidate_and_no_agent(self):
        """环境故障后重验原候选，不再调用开发 Agent，保留旧报告且通过后只创建一次交付操作。"""
        command = self.command()
        before = self.worker.get(self.rid)
        self.assertEqual(before.run.retries_left, 1)
        receipt = self.post(command)
        self.assertEqual(receipt.status_code, 202, receipt.text)
        self.assertEqual(receipt.json()["status"], "VERIFYING")
        current = self.worker.get(self.rid)
        self.assertEqual(current.steps[:-1], before.steps)
        self.assertEqual(current.steps[-1].step_id, "verify-2")
        self.assertEqual(current.candidate, before.candidate)
        self.assertEqual(current.run.retries_left, before.run.retries_left)
        self.assertIsNone(current.operation)
        now = time_ns() // 1_000_000 + 300_000
        ticket = self.worker.claim(self.rid, "verify-2", "verifier", now=now, ttl=10_000)
        self.assertIsNotNone(ticket)
        self.assertEqual(self.post(command).json(), receipt.json())
        passed = VerificationReport(report_id=str(uuid4()), run_id=self.rid, candidate_sha="c" * 40,
                                    verdict=Verdict.PASS, checks=(CheckResult(label="通过", passed=True),),
                                    evidence_ref="internal", created_at=now)
        result = StepResult(event=WorkflowEvent.VERIFIED, report=passed)
        self.assertTrue(self.worker.finish(ticket, now=now, result=result))
        final = self.http.get(self.url).json()
        self.assertEqual(final["status"], "DELIVERING")
        self.assertEqual(final["report"]["report_id"], passed.report_id)
        self.assertEqual(final["previous_reports"][0]["report_id"], command["report_id"])
        self.assertEqual(final["allowed_actions"], [])
        self.assertEqual(self.post(command).json(), receipt.json())
        self.assertEqual(self.post(command | {"request_id": "new", "expected_version": final["version"],
                                               "report_id": passed.report_id}).status_code, 409)
        with self.worker._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_operations").fetchone()[0], 1)

    def test_legacy_loader_error_and_completed_repair_without_patch(self):
        """旧测试加载失败且修复没有新提交时，即使开发修复次数耗尽也允许重验原版本。"""
        command = self.command(legacy=True)
        before = self.worker.get(self.rid)
        self.assertEqual(before.run.retries_left, 0)
        self.assertEqual(self.post(command).status_code, 202)
        current = self.worker.get(self.rid)
        self.assertEqual(current.steps[:-1], before.steps)
        self.assertEqual(current.steps[-1].step_id, "verify-2")
        self.assertEqual(current.run.retries_left, 0)

    def test_wrong_actor_version_report_candidate_and_business_failure_are_rejected(self):
        """非任务所有者、版本或证据不匹配及已确认的业务失败都不能通过原提交重验绕过修复。"""
        command = self.command()
        app.dependency_overrides[local_actor] = lambda: "other"
        self.assertEqual(self.post(command).status_code, 404)
        app.dependency_overrides[local_actor] = lambda: "tester"
        for change in ({"candidate_sha": "d" * 40}, {"report_id": "other"}, {"expected_version": 1}):
            self.assertEqual(self.post(command | change).status_code, 409)
        with self.worker._transaction(write=True) as db:
            db.execute("UPDATE workflow_reports SET verdict='FAIL', checks_json=?",
                       ('[{"label":"test_add.test_sum · AssertionError","passed":false}]',))
        self.assertEqual(self.http.get(self.url).json()["allowed_actions"], [])
        self.assertEqual(self.post(command).status_code, 409)

    def test_concurrent_requests_enqueue_once_and_validate_payload_on_replay(self):
        """重复的并发重验请求返回同一回执，只新增一个验收步骤，同一请求号不得替换提交。"""
        command = self.command()
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(self.post, [command, command]))
        self.assertEqual([r.status_code for r in answers], [202, 202])
        self.assertEqual(answers[0].json(), answers[1].json())
        self.assertEqual(self.post(command | {"request_id": "other"}).status_code, 409)
        self.assertEqual(self.post(command | {"candidate_sha": "a" * 40}).status_code, 409)
        self.assertEqual(sum(s.kind is StepKind.VERIFY for s in self.worker.get(self.rid).steps), 2)

    def test_event_failure_rolls_back_step_and_state(self):
        """写入重验事件失败时，新验收步骤和任务状态变化必须一起回滚。"""
        command = self.command()
        before = self.worker.get(self.rid)
        with self.worker._transaction(write=True) as db:
            db.execute("""CREATE TRIGGER deny BEFORE INSERT ON workflow_outbox
                          BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.post(command)
        self.assertEqual(self.worker.get(self.rid), before)
