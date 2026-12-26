"""只在临时目录做真实 Git 和 SQLite 读写。替代的是模型回答和 GitHub 的网络传输。"""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from agent_workflow.api.board import LocalTaskBoard
from agent_workflow.adapters.github import GitHubDraftGateway
from agent_workflow.adapters.verification import TestVerifier, IsolatedTests, _RUNNER
from agent_workflow.adapters.workspace import WorkspaceError, WorkspaceManager, git
from agent_workflow.workflow.entities import StepKind, StepPurpose, TaskSpec, Verdict
from agent_workflow.workflow.executor import confirm_result
from agent_workflow.workflow.repository import Repository, branch
from agent_workflow.workflow.runner import HealthCheckResult, WorkerOutcome
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.state import WorkflowState
from agent_workflow.workflow.turn_store import ExecutionJournal
from agent_workflow.workflow.worker import DefaultWorkflowRunner
from tests.sqlite_fixture import prepare_database


@dataclass(frozen=True)
class LocalRepo(WorkspaceManager):
    def remote(self, run):
        return str(self.root / "origin.git")


class FixtureTests:
    # 仅执行下方固定的临时代码，不允许用于业务。设置环境变量还可联调真实系统沙箱。
    def run(self, tree, added):
        result = subprocess.run([sys.executable, "-I", "-B", "-c", _RUNNER, "", *added],
                                cwd=tree, capture_output=True, text=True, timeout=10)
        return result.returncode, result.stderr + result.stdout


@dataclass(frozen=True)
class Editor:
    journal: ExecutionJournal
    candidates: WorkspaceManager
    workspace: Path | None = None

    def health_check(self):
        return HealthCheckResult(True, "offline")

    def execute(self, run, step, *, prompt):
        clock = self.candidates.clock
        session = str(uuid4())
        attempt = self.journal.begin(run, step, session, prompt, clock)
        self.journal.check_before_input(run, step, clock)
        path = self.workspace
        if step.purpose is StepPurpose.DEVELOP:
            (path / "calc.py").write_text("def add(a,b): return a-b\n")
        elif step.purpose is StepPurpose.WRITE_TESTS:
            assert "测试 Agent" in prompt
            assert (path / "calc.py").exists()
            (path / "test_calc.py").write_text(
                "import unittest, calc\nclass Calc(unittest.TestCase):\n"
                "    def test_add(self): self.assertEqual(calc.add(2,3),5)\n")
        else:
            assert "test_add" in prompt
            assert (path / "test_calc.py").exists()
            (path / "calc.py").write_text("def add(a,b): return a+b\n")
        return confirm_result(self, run, step, attempt, session_id=session, answer="已修改", clock=clock)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        seed = self.root / "source"
        seed.mkdir()
        git(seed, "init", "-b", "main")
        (seed / "README.md").write_text("seed")
        git(seed, "add", ".")
        git(seed, "commit", "-m", "base")
        self.base = git(seed, "rev-parse", "HEAD")
        self.origin = self.root / "origin.git"
        git(seed, "clone", "--bare", "--no-local", str(seed), str(self.origin))
        self.db = self.root / "test.sqlite3"
        prepare_database(self.db)
        self.store = SQLiteWorkerStore(self.db, supported_kinds=tuple(StepKind))
        spec = TaskSpec(title="计算器", criteria="加法返回正确的和", agent="Code Agent", kind="新功能",
                        priority="中", repository="https://github.com/demo/repo.git", target_branch="main")
        self.store.create(spec, submitted_by="local", request_id="test", now=100)
        self.now = 10000
        self.manager = LocalRepo(self.root, ("demo/repo",), lambda: self.now)
        tests = IsolatedTests("python:3.12-slim") if os.getenv("WORKFLOW_SANDBOX_TEST") else FixtureTests()
        self.runner = DefaultWorkflowRunner(
            store=self.store, executor=Editor(ExecutionJournal(self.db), self.manager),
            workspaces=self.manager, gateway=GitHubDraftGateway(self.manager),
            verifier=TestVerifier(self.manager, tests), now_ms=self.manager.clock)
        self.transport = self.enterContext(patch.object(GitHubDraftGateway, "_api", side_effect=self.api))
        self.posted = []
        self.lose_reply = False
        self.wrong_sha = False

    def api(self, path, body=None):
        if body:
            self.posted.append(body)
            if self.lose_reply:
                raise subprocess.TimeoutExpired("gh", 1)
            return {}
        created = self.posted[0]
        sha = git(self.origin, "rev-parse", "refs/heads/" + created["head"])
        repo = {"full_name": "demo/repo"}
        return [[dict(created, state="open", number=7, html_url="https://github.com/demo/repo/pull/7",
                      head=dict(ref=created["head"], sha=self.base if self.wrong_sha else sha, repo=repo),
                      base=dict(ref="main", sha=self.base, repo=repo))]]

    def step(self, expected):
        self.now += 10000
        self.runner.run_once("worker")
        snap = self.store.get(1)
        self.assertEqual(snap.run.status, expected, snap.steps[-1])
        return snap

    def through_verification(self):
        develop = self.step(WorkflowState.EXECUTING)
        self.assertEqual(develop.steps[-1].purpose, StepPurpose.WRITE_TESTS)
        test = self.step(WorkflowState.VERIFYING)
        failed = self.step(WorkflowState.EXECUTING)
        self.assertEqual(failed.report.verdict, Verdict.FAIL)
        self.assertEqual(failed.run.retries_left, 0)
        self.assertEqual(failed.steps[-1].purpose, StepPurpose.REPAIR)
        fixed = self.step(WorkflowState.VERIFYING)
        cache = self.manager.cache(fixed.run)
        self.assertEqual(git(cache, "rev-parse", fixed.run.candidate_sha + "^"), test.run.candidate_sha)
        self.assertEqual(git(cache, "rev-parse", test.run.candidate_sha + "^"), develop.run.candidate_sha)
        ready = self.step(WorkflowState.DELIVERING)
        self.assertEqual(ready.report.verdict, Verdict.PASS)
        self.assertEqual(ready.report.candidate_sha, fixed.run.candidate_sha)
        self.assertEqual(ready.steps[-1].kind, StepKind.DELIVER)
        self.assertEqual(self.posted, [])
        return ready

    def test_full_flow_verified_head_and_one_pr(self):
        ready = self.through_verification()
        done = self.step(WorkflowState.READY)
        self.assertEqual(done.operation.remote_sha, ready.report.candidate_sha)
        self.assertEqual(done.operation.pr_number, 7)
        detail = LocalTaskBoard(self.store).detail(1, actor="local")
        self.assertEqual(detail.delivery.pr_url, "https://github.com/demo/repo/pull/7")
        self.assertEqual(detail.delivery.remote_sha, detail.report.candidate_sha)
        self.assertEqual(detail.allowed_actions, [])
        self.assertEqual(git(self.origin, "rev-parse", "main"), self.base)
        self.assertEqual(self.runner.run_once("worker"), WorkerOutcome.IDLE)
        self.assertEqual(len(self.posted), 1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(DISTINCT sdk_session_id) FROM workflow_agent_turns").fetchone()[0], 3)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_response_loss_only_reads_original_operation(self):
        ready = self.through_verification()
        self.lose_reply = True
        self.step(WorkflowState.UNKNOWN)
        done = self.step(WorkflowState.READY)
        self.assertEqual(done.operation.operation_id, ready.operation.operation_id)
        self.assertEqual(len(self.posted), 1)

    def test_wrong_pr_head_blocks(self):
        self.through_verification()
        self.wrong_sha = True
        self.step(WorkflowState.BLOCKED)
        self.assertEqual(len(self.posted), 1)

    def test_lost_sender_cannot_acquire_another_post(self):
        ready = self.through_verification()
        op = ready.operation.operation_id
        old = self.store.claim(1, ready.steps[-1].step_id, "a", now=self.now, ttl=100)
        self.assertTrue(self.store.authorize_send(old, op, now=self.now, claim_send=True))
        self.now += 100
        new = self.store.claim(1, old.step_id, "b", now=self.now, ttl=100)
        self.assertFalse(self.store.authorize_send(old, op, now=self.now, claim_send=True))
        self.assertFalse(self.store.authorize_send(new, op, now=self.now, claim_send=True))

    def test_test_agent_cannot_modify_code(self):
        snap = self.step(WorkflowState.EXECUTING)
        step = replace(snap.steps[-1], epoch=1)
        with self.manager.prepare(snap.run, step) as path:
            (path / "calc.py").write_text("# invalid\n")
            with self.assertRaises(WorkspaceError):
                self.manager.commit(snap.run, step, path)
        self.assertIsNone(self.manager.find(snap.run, step))

    def test_reject_invalid_names_and_unregistered_repository(self):
        for address in ("file:///etc/passwd", "https://token@github.com/demo/test.git",
                        "https://github.com/demo/../x", "https://other/demo/repo.git"):
            with self.assertRaises(ValueError):
                Repository.parse(address)
        for value in ("--mirror", "HEAD", "../main", "bad:remote", "refs/heads/master"):
            with self.assertRaises(ValueError):
                branch(value)
        with self.assertRaises(WorkspaceError):
            self.manager.cache(replace(self.store.get(1).run, repository="git@github.com:bad/repo"))

    def test_base_moves_before_publish_no_push_or_pr(self):
        ready = self.through_verification()
        # 等待验收期间有人更新了 main。旧报告不再能为新的合并基线授权。
        seed = self.root / "source"
        git(seed, "commit", "--allow-empty", "-m", "advance")
        git(seed, "push", str(self.origin), "main")
        blocked = self.step(WorkflowState.BLOCKED)
        self.assertIn("基线已变化", blocked.steps[-1].error)
        self.assertFalse(self.posted)
        self.assertFalse(git(self.origin, "for-each-ref", "refs/heads/" + ready.candidate.source_branch))

    def test_cache_pins_base_per_session_and_isolates_attempts(self):
        run = self.store.get(1).run
        step = replace(self.store.get(1).steps[0], epoch=1)
        with self.manager.prepare(run, step) as first:
            (first / "private.py").write_text("only_in_first_attempt = True")
            self.assertFalse((first / ".git").exists())
            with self.manager.prepare(run, replace(step, epoch=2)) as second:
                self.assertNotEqual(first, second)
                self.assertFalse((second / "private.py").exists())
        self.assertFalse(first.exists())
        seed = self.root / "source"
        git(seed, "commit", "--allow-empty", "-m", "advance")
        git(seed, "push", str(self.origin), "main")
        other = replace(run, session_id=str(uuid4()))
        with self.manager.prepare(other, step):
            self.assertEqual(self.manager.cache(run), self.manager.cache(other))
            self.assertEqual(self.manager.base(other), git(seed, "rev-parse", "HEAD"))
        with self.manager.prepare(run, replace(step, epoch=3)):
            self.assertEqual(self.manager.base(run), self.base)

    def test_no_repair_budget_blocks_without_delivery(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE workflow_runs SET retries_left=0")
        self.step(WorkflowState.EXECUTING)
        self.step(WorkflowState.VERIFYING)
        stopped = self.step(WorkflowState.BLOCKED)
        self.assertEqual(stopped.report.verdict, Verdict.FAIL)
        self.assertIsNone(stopped.operation)
        self.assertEqual(self.runner.run_once("other"), WorkerOutcome.IDLE)
        self.transport.assert_not_called()

    def test_no_executed_new_tests_retries_only_verification_then_stops(self):
        self.step(WorkflowState.EXECUTING)
        self.step(WorkflowState.VERIFYING)
        with patch.object(type(self.runner.verifier.tests), "run",
                          return_value=(0, '{"count":5,"added":0,"failed":[]}')) as command:
            one = self.step(WorkflowState.VERIFYING)
            self.assertIs(one.report.verdict, Verdict.INCONCLUSIVE)
            self.assertEqual(self.runner.run_once("other"), WorkerOutcome.IDLE)
            self.step(WorkflowState.VERIFYING)
            final = self.step(WorkflowState.BLOCKED)
        self.assertEqual(command.call_count, 3)
        self.assertEqual(final.run.retries_left, 1)
        self.assertEqual(len(final.steps), 3)
        self.assertIsNone(final.operation)
        self.transport.assert_not_called()

    @unittest.skipUnless(os.getenv("WORKFLOW_SANDBOX_TEST"), "设置 WORKFLOW_SANDBOX_TEST=1 验证平台沙箱")
    def test_sandbox_denies_sibling_read_and_source_write(self):
        # 即使测试代码知道绝对路径，也不能读取工作区外的文件或改写被验收的提交。
        secret = self.root / "sibling.txt"
        secret.write_text("fixture")
        tree = self.root / "source"
        test = tree / "test_isolation.py"
        test.write_text(
            "from pathlib import Path\nimport unittest\n"
            "class Isolation(unittest.TestCase):\n"
            "    def test_protected(self):\n"
            f"        with self.assertRaises(OSError): Path({str(secret)!r}).read_text()\n"
            "        with self.assertRaises(OSError): Path(__file__).write_text('changed')\n")
        code, output = self.runner.verifier.tests.run(tree, [test.name])
        self.assertEqual(code, 0, output)
        self.assertIn('"added": 1', output)
