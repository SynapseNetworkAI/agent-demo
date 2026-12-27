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
from agent_workflow.workflow.domain.entities import StepKind, StepPurpose, TaskSpec, Verdict
from agent_workflow.workflow.execution.executor import confirm_result
from agent_workflow.workflow.domain.repository import Repository, branch
from agent_workflow.workflow.execution.contracts import HealthCheckResult, WorkerOutcome
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowState
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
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
                      base=dict(ref=created["base"], sha=git(self.origin, "rev-parse", created["base"]), repo=repo))]]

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

    def test_git_failure_requeues_same_step_and_runs_first_attempt(self):
        """Git 准备失败后手动重试仍领取原步骤，租约代次递增，首次真正调用 Agent 的尝试号仍为一。"""
        # 第一次领取时访问一个不存在的本地仓库，触发真实 Git 错误。恢复地址后走原队列。
        with patch.object(LocalRepo, "remote", return_value=str(self.root / "missing.git")):
            blocked = self.step(WorkflowState.BLOCKED)
        journal = self.runner.executor.journal
        self.assertIsNone(journal.latest(1, "execute-1"))
        self.assertEqual(LocalTaskBoard(self.store).detail(1, actor="local").allowed_actions, ["RETRY"])
        self.store.retry(1, actor="local", request_id="retry-workspace",
                         expected_version=blocked.run.version, now=self.now)

        # Worker 再次领取成功后才登记第一次调用。后续照常安排编写测试，开发步骤没有复制。
        developed = self.step(WorkflowState.EXECUTING)
        attempt = journal.latest(1, "execute-1")
        self.assertEqual((attempt.epoch, attempt.attempt_no), (2, 1))
        self.assertEqual([s.purpose for s in developed.steps], [StepPurpose.DEVELOP, StepPurpose.WRITE_TESTS])

    def test_full_flow_verified_head_and_one_pr(self):
        """开发、补测试、验收完成后只创建一个草稿 PR，远端提交与验收版本一致，目标分支保持不变。"""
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
        """创建 PR 后响应丢失时，接管者按原操作编号回读，不能再发一次创建请求。"""
        ready = self.through_verification()
        self.lose_reply = True
        self.step(WorkflowState.UNKNOWN)
        done = self.step(WorkflowState.READY)
        self.assertEqual(done.operation.operation_id, ready.operation.operation_id)
        self.assertEqual(len(self.posted), 1)

    def test_missing_target_from_main_reaches_pr_without_pushing_code_into_target(self):
        """只有 main 时从它建立缺失的目标分支，开发代码通过独立任务分支发起 PR。"""
        # 模拟从看板提交 codex/test01。这个临时远端只有 main，没有 master。
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE workflow_runs SET target_branch='codex/test01' WHERE run_id=1")
        ready = self.through_verification()
        self.assertEqual(git(self.origin, "rev-parse", "codex/test01"), self.base)
        self.assertNotEqual(ready.run.candidate_sha, self.base)
        self.step(WorkflowState.READY)
        self.assertEqual(self.posted[0]["base"], "codex/test01")
        self.assertNotEqual(self.posted[0]["head"], "codex/test01")
        self.assertEqual(git(self.origin, "rev-parse", "codex/test01"), self.base)
        self.assertEqual(git(self.origin, "rev-parse", "main"), self.base)

    def test_existing_target_wins_and_missing_target_prefers_master(self):
        """已存在的目标分支优先使用，缺失时若 master 和 main 都存在则从 master 建立。"""
        # 三个分支的内容不同，防止测试仅凭分支名就误判基线正确。
        seed = self.root / "source"
        for name in ("master", "topic/existing"):
            (seed / "README.md").write_text(name)
            git(seed, "commit", "-am", name)
            git(seed, "push", str(self.origin), "HEAD:refs/heads/" + name)
        snap = self.store.get(1)
        for target, expected in (("topic/existing", "topic/existing"), ("topic/new", "master")):
            run = replace(snap.run, session_id=str(uuid4()), target_branch=target)
            with self.subTest(target=target), self.manager.prepare(run, snap.steps[0]) as tree:
                self.assertEqual((tree / "README.md").read_text(), expected)
                self.assertEqual(self.manager.base(run), git(self.origin, "rev-parse", expected))
                self.assertEqual(git(self.origin, "rev-parse", target), self.manager.base(run))

    def test_no_master_or_main_blocks_before_agent_without_using_default_branch(self):
        """目标、master 和 main 都不存在时，在调用模型前阻止执行，不能擅自改用其他默认分支。"""
        # 即使 HEAD 指向有效的 develop，也不能自行决定用它创建目标分支。
        git(self.origin, "branch", "-m", "main", "develop")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE workflow_runs SET target_branch='topic/new' WHERE run_id=1")
        blocked = self.step(WorkflowState.BLOCKED)
        for name in ("topic/new", "master", "main"):
            self.assertIn(name, blocked.steps[-1].error)
        self.assertIsNone(self.runner.executor.journal.latest(1, "execute-1"))
        self.assertEqual(git(self.origin, "for-each-ref", "--format=%(refname)", "refs/heads"),
                         "refs/heads/develop")

    def test_concurrent_create_uses_other_writers_commit_even_on_fast_forward(self):
        """并发创建目标分支时保留抢先创建者的提交，即使可快进也不能强推覆盖。"""
        # 在查询和推送之间，另一位开发者从较早的提交创建了目标。普通 push 会快进它。
        seed = self.root / "source"
        git(seed, "commit", "--allow-empty", "-m", "new main")
        git(seed, "push", str(self.origin), "main")
        snap = self.store.get(1)
        run = replace(snap.run, target_branch="topic/race")
        pushes = []

        def race(cache, *args, **kwargs):
            if args[0] == "push":
                pushes.append(args)
                git(self.origin, "branch", "topic/race", self.base)
            return git(cache, *args, **kwargs)

        with patch("agent_workflow.adapters.workspace.git", side_effect=race):
            with self.manager.prepare(run, snap.steps[0]):
                self.assertEqual(self.manager.base(run), self.base)
        self.assertEqual(len(pushes), 1)
        self.assertEqual(git(self.origin, "rev-parse", "topic/race"), self.base)

    def test_failed_remote_query_never_creates_target(self):
        """远端引用查询失败时不能推断分支不存在，不执行创建分支的推送。"""
        snap = self.store.get(1)
        run = replace(snap.run, target_branch="topic/new")
        with patch.object(LocalRepo, "remote", return_value=str(self.root / "missing.git")), \
                patch("agent_workflow.adapters.workspace.git", wraps=git) as commands:
            with self.assertRaisesRegex(WorkspaceError, "ls-remote"), self.manager.prepare(run, snap.steps[0]):
                self.fail("不能将远端查询失败误判为目标分支不存在")
        self.assertNotIn("push", [call.args[1] for call in commands.call_args_list])

    def test_failed_push_does_not_pin_parent_or_start_development(self):
        """分支保护导致创建失败时不固定基线，解除限制后可以从实际远端提交重新准备。"""
        snap = self.store.get(1)
        run = replace(snap.run, target_branch="topic/denied")

        def refuse(cache, *args, **kwargs):
            if args[0] == "push":
                raise WorkspaceError("分支保护拒绝写入")
            return git(cache, *args, **kwargs)

        with patch("agent_workflow.adapters.workspace.git", side_effect=refuse):
            with self.assertRaisesRegex(WorkspaceError, "topic/denied.*分支保护"), \
                    self.manager.prepare(run, snap.steps[0]):
                self.fail("远端创建失败时不能检出主干代替目标分支")
        ref = self.manager.prefix(run) + "/base"
        self.assertFalse(git(self.manager.cache(run), "for-each-ref", ref))
        with self.manager.prepare(run, snap.steps[0]):
            self.assertEqual(git(self.origin, "rev-parse", run.target_branch), self.base)

    def test_expired_lease_prevents_remote_creation_after_slow_fetch(self):
        """拉取主干期间租约到期，旧 Worker 不得创建远端分支或登记 Agent 调用。"""
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE workflow_runs SET target_branch='topic/expired' WHERE run_id=1")

        def slow_fetch(cache, *args, **kwargs):
            output = git(cache, *args, **kwargs)
            if args[0] == "fetch":
                self.now += self.runner.policy.ttl_ms
            return output

        with patch("agent_workflow.adapters.workspace.git", side_effect=slow_fetch):
            self.assertIs(self.runner.run_once("worker"), WorkerOutcome.LEASE_LOST)
        self.assertFalse(git(self.origin, "for-each-ref", "refs/heads/topic/expired"))
        self.assertIsNone(self.runner.executor.journal.latest(1, "execute-1"))

    def test_deleted_target_is_not_recreated_after_baseline_was_pinned(self):
        """基线固定后目标分支被删除，后续准备仍复用基线，交付前检查阻断发布且不重建分支。"""
        snap = self.store.get(1)
        run = replace(snap.run, target_branch="topic/temp")
        with self.manager.prepare(run, snap.steps[0]):
            self.assertEqual(self.manager.base(run), self.base)
        git(self.origin, "branch", "-D", "topic/temp")
        # 恢复任务只读已固定的基线。发布前独立检查，不能替用户恢复已删除的分支。
        with self.manager.prepare(run, replace(snap.steps[0], epoch=2)):
            self.assertEqual(self.manager.base(run), self.base)
        with self.assertRaisesRegex(WorkspaceError, "基线已变化"):
            self.manager.preflight(run)
        self.assertFalse(git(self.origin, "for-each-ref", "refs/heads/topic/temp"))

    def test_wrong_pr_head_blocks(self):
        """回读的 PR 源提交与验收结果不符时阻止交付，不能通过重复建 PR 消除冲突。"""
        self.through_verification()
        self.wrong_sha = True
        self.step(WorkflowState.BLOCKED)
        self.assertEqual(len(self.posted), 1)

    def test_lost_sender_cannot_acquire_another_post(self):
        """创建 PR 的发送权只能取得一次，原持有人和接管者都不能重复取得。"""
        ready = self.through_verification()
        op = ready.operation.operation_id
        old = self.store.claim(1, ready.steps[-1].step_id, "a", now=self.now, ttl=100)
        self.assertTrue(self.store.authorize_send(old, op, now=self.now, claim_send=True))
        self.now += 100
        new = self.store.claim(1, old.step_id, "b", now=self.now, ttl=100)
        self.assertFalse(self.store.authorize_send(old, op, now=self.now, claim_send=True))
        self.assertFalse(self.store.authorize_send(new, op, now=self.now, claim_send=True))

    def test_test_agent_cannot_modify_code(self):
        """测试 Agent 越权修改业务代码时拒绝提交，工作区中不能留下可采纳的候选引用。"""
        snap = self.step(WorkflowState.EXECUTING)
        step = replace(snap.steps[-1], epoch=1)
        with self.manager.prepare(snap.run, step) as path:
            (path / "calc.py").write_text("# invalid\n")
            with self.assertRaises(WorkspaceError):
                self.manager.commit(snap.run, step, path)
        self.assertIsNone(self.manager.find(snap.run, step))

    def test_reject_invalid_names_and_unregistered_repository(self):
        """非法仓库地址、分支名称以及未登记的仓库都不能进入受控工作区。"""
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
        """发布前发现目标分支已有新提交时立即停止，不能推送任务分支或创建 PR。"""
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
        """同仓库任务共享 Git 缓存但各自固定基线。每次尝试的临时文件相互隔离并在退出后清理。"""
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
        """验收确认业务失败且修复次数已耗尽时停止调度，不启动交付或访问 GitHub。"""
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
        """没有实际运行新增用例时只重试验收，达到上限后停止，保留开发修复次数。"""
        self.step(WorkflowState.EXECUTING)
        self.step(WorkflowState.VERIFYING)
        with patch.object(type(self.runner.verifier.tests), "run",
                          return_value=(0, '{"count":5,"added":0,"failed":[],"errors":[]}')) as command:
            one = self.step(WorkflowState.VERIFYING)
            self.assertIs(one.report.verdict, Verdict.INCONCLUSIVE)
            self.assertIn("未运行有效的新增测试", one.report.checks[0].label)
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
        """真实沙箱允许执行新增用例，但禁止读取工作树外的相邻文件或改写候选源码。"""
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
