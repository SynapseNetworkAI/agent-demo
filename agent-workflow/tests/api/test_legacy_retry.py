"""历史 UNKNOWN 只有本机原始会话可证明首步拒绝时才允许人工重试。"""

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.config import load_settings
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from tests.workflow.test_execution_journal import JournalFixture
from tests.workflow.test_harness import rejected_input


@skipUnless(shutil.which("zstd"), "旧版会话取证仅在安装 zstd 时可用")
class LegacyRetryTests(JournalFixture):
    def setUp(self):
        super().setUp()
        settings = load_settings()
        root = Path(self.path).resolve().parent
        profile = replace(settings.profile("ds_v1"), home_root=root/"homes", workspace_root=root/"work")
        self.enterContext(patch("agent_workflow.api.main.get_settings",
                                return_value=replace(settings, profiles={profile.name: profile})))
        self.enterContext(patch.dict(app.dependency_overrides, {
            database_path: lambda: self.path, local_actor: lambda: "tester",
        }))
        self.http = self.enterContext(TestClient(app))
        self.url = f"/api/tasks/{self.run_id}"
        session = self.snapshot.run.session_id
        sdk = "session-" + "a"*32
        invocation = self.journal.begin(self.snapshot.run, self.step, sdk, "旧输入", lambda: 3_000)
        unknown = AttemptFailure(status=AttemptStatus.UNKNOWN, error_code=AttemptErrorCode.INTERRUPTED,
                                 error_message="旧版只保留 HTTP 400", finish_reason="error")
        self.journal.record_failure(self.ticket, invocation, unknown, clock=lambda: 4_000)
        with self.db:
            for table in ("workflow_runs", "workflow_agent_turns"):
                self.db.execute(f"UPDATE {table} SET harness_profile=?", (profile.name,))
        self.archive = profile.home_root/session/"sessions"/"project"/sdk/"session.v4.jsonl.zstd"
        self.archive.parent.mkdir(parents=True)
        self.header = {"type": "session", "version": 4, "id": sdk, "cwd": str(profile.workspace_root/session),
                       "isSeeded": False}
        self.request = {"request_id": "again", "expected_version": 3}

    def write_events(self, *, after_tool=False):
        events = rejected_input("old-model", after_tool=after_tool).events
        raw = "\n".join(json.dumps(event) for event in [self.header, *events])
        self.archive.write_bytes(subprocess.check_output(["zstd", "-qc"], input=raw.encode()))

    def test_verify_then_recheck_on_post_and_preserve_the_pause_event(self):
        """查看旧任务只核实重试资格，提交时重新检查归档，授权成功后仍保留原暂停事件。"""
        self.write_events()
        detail = self.http.get(self.url).json()
        self.assertEqual(detail["allowed_actions"], ["RETRY"])
        self.assertIn("old-model", detail["error"])
        self.assertEqual(self.journal.latest(self.run_id, "execute-1").status, "UNKNOWN")
        self.write_events(after_tool=True)
        self.assertEqual(self.http.post(self.url+"/retry", json=self.request).status_code, 409)
        self.write_events()
        self.assertEqual(self.http.post(self.url+"/retry", json=self.request).status_code, 202)
        last = self.journal.latest(self.run_id, "execute-1")
        self.assertEqual((last.status, last.error_code, last.retryable), ("FAILED", "SDK_REJECTED", True))
        self.assertEqual([e.event_type for e in self.store.events(self.run_id, after_seq=2, limit=10)],
                         ["STEP_PAUSED", "MANUAL_RETRY"])

    def test_missing_corrupt_or_different_session_never_grants_a_retry(self):
        """旧归档丢失、损坏或来自其他会话时不提供重试入口，直接提交重试也会被拒绝。"""
        self.assertEqual(self.http.get(self.url).json()["allowed_actions"], [])
        self.archive.write_bytes(b"bad")
        self.assertEqual(self.http.get(self.url).json()["allowed_actions"], [])
        self.header["id"] = "some-other-session"
        self.write_events()
        self.assertEqual(self.http.post(self.url+"/retry", json=self.request).status_code, 409)
