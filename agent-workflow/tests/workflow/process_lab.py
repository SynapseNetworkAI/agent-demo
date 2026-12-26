"""第 14 题手写测试。在 agent-workflow 目录按类运行，第一步只测分派。

    .venv/bin/python -m unittest tests.workflow.process_lab.ProcessTests -v

这里主动调用待写方法。保留占位符时会看到 NotImplementedError。
测试只替换当前练习的下游依赖，不需要数据库、模型密钥或真实验收环境。
"""

import unittest
from dataclasses import replace
from unittest.mock import create_autospec, patch

from agent_workflow.workflow.domain.entities import (
    Candidate, CheckResult, StepKind, StepStatus, VerificationReport, Verdict,
    WorkflowRun, WorkflowStep,
)
from agent_workflow.workflow.execution.contracts import AgentExecutor, AgentResult, Verifier
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import Lease, RunSnapshot, StepResult, WorkerStore
from agent_workflow.workflow.scheduling.runner import ClaimedStep, DefaultWorkflowRunner


# 工单 17 的两个时刻。工单分类始终是“缺陷修复”，变化的是本次领取的步骤类型。
RUN = WorkflowRun(
    run_id=17, session_id="s17", submitted_by="local", request_id="req17",
    title="修复磁盘告警边界", criteria="剩余 20 GiB 不告警", kind="缺陷修复",
    priority="中", agent="Code Agent", repository="agent-demo", target_branch="main",
    status=WorkflowState.EXECUTING, version=2, retries_left=1, candidate_sha=None,
    created_at=1, updated_at=10,
)
EXECUTE = WorkflowStep(
    run_id=17, step_id="execute-1", kind=StepKind.EXECUTE, status=StepStatus.RUNNING,
    owner="A", epoch=1, lease_until=30010, turn_id=None, error=None, created_at=1, updated_at=10,
)
CANDIDATE = Candidate(
    run_id=17, step_id="execute-1", candidate_sha="a" * 40, source_branch="agent/17",
    diff_ref="diff-17", created_at=20,
)
VERIFY = replace(EXECUTE, step_id="verify-1", kind=StepKind.VERIFY, created_at=21, updated_at=30)
VERIFYING = replace(RUN, status=WorkflowState.VERIFYING, version=4,
                    candidate_sha=CANDIDATE.candidate_sha, updated_at=30)
REPORT = VerificationReport(
    report_id="report-1", run_id=17, candidate_sha=CANDIDATE.candidate_sha,
    verdict=Verdict.PASS, checks=(CheckResult(label="20 GiB 边界", passed=True),),
    evidence_ref="test-log-1", created_at=40,
)
FAILED = replace(REPORT, verdict=Verdict.FAIL, checks=(
    CheckResult(label="19 GiB 正常告警", passed=True),
    CheckResult(label="20 GiB 仍然误报", passed=False),
))


def claimed(run=RUN, step=EXECUTE, *, candidate=None, report=None) -> ClaimedStep:
    """构造领取后的输入，只放当前步骤。验收用例不要求提前开放 SQLite 的 VERIFY 队列。"""
    ticket = Lease(run_id=run.run_id, step_id=step.step_id, owner=step.owner,
                   epoch=step.epoch, lease_until=step.lease_until, run_version=run.version)
    snapshot = RunSnapshot(run=run, steps=(step,), candidate=candidate, report=report,
                           approval=None, operation=None, last_seq=run.version)
    return ClaimedStep(ticket=ticket, snapshot=snapshot, step=step)


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.store = create_autospec(WorkerStore, instance=True)
        self.executor = create_autospec(AgentExecutor, instance=True)
        self.verifier = create_autospec(Verifier, instance=True)
        self.runner = DefaultWorkflowRunner(store=self.store, executor=self.executor,
                                            verifier=self.verifier, now_ms=lambda: 50)

    def tearDown(self):
        # 输入已经是领取后的快照。只有外层 run_once 才负责领取和提交。
        self.assertEqual(self.store.method_calls, [])


class ProcessTests(RunnerCase):
    """只测 _process。替换两个下游，即使它们尚未手写也能先验证路由。"""

    def setUp(self):
        super().setUp()
        # Runner 是冻结的 dataclass，在类上临时替换方法，测试结束自动还原。
        self.execute = self.enterContext(patch.object(DefaultWorkflowRunner, "_execute"))
        self.verify = self.enterContext(patch.object(DefaultWorkflowRunner, "_verify"))
        self.execute.return_value = StepResult(event=WorkflowEvent.PATCH_READY,
                                               turn_id="t1", candidate=CANDIDATE)
        self.verify.return_value = StepResult(event=WorkflowEvent.VERIFIED, report=REPORT)

    def test_execute_forwards_the_same_work_and_result(self):
        work = claimed()
        result = self.runner._process(work)
        self.execute.assert_called_once_with(work)
        self.assertIs(self.execute.call_args.args[0], work)
        self.verify.assert_not_called()
        self.assertIs(result, self.execute.return_value)

    def test_verify_never_starts_another_agent_turn(self):
        work = claimed(VERIFYING, VERIFY, candidate=CANDIDATE)
        result = self.runner._process(work)
        self.verify.assert_called_once_with(work)
        self.execute.assert_not_called()
        self.executor.execute.assert_not_called()
        self.assertIs(result, self.verify.return_value)

    def test_steps_from_other_phases_are_rejected(self):
        for kind in (StepKind.VERIFY, StepKind.DELIVER, StepKind.RECONCILE):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.runner._process(claimed(step=replace(EXECUTE, kind=kind)))
        self.execute.assert_not_called()
        self.verify.assert_not_called()

    def test_reclaimed_step_pauses_before_repeating_a_side_effect(self):
        # 旧 Worker 可能已经改过文件。当前练习还没有恢复证据，不能盲目重复执行。
        result = self.runner._process(claimed(step=replace(EXECUTE, epoch=2)))
        self.assertIsNone(result.event)
        self.assertTrue(result.error)
        self.execute.assert_not_called()
        self.verify.assert_not_called()

    def test_new_repair_step_is_not_a_reclaim(self):
        repair = replace(EXECUTE, step_id="execute-2", epoch=1)
        work = claimed(replace(RUN, version=6, retries_left=0, candidate_sha=CANDIDATE.candidate_sha),
                       repair, candidate=CANDIDATE, report=FAILED)
        self.execute.return_value = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, turn_id="t2")
        self.assertIs(self.runner._process(work), self.execute.return_value)
        self.execute.assert_called_once_with(work)
        self.verify.assert_not_called()


class PromptTests(RunnerCase):
    def test_prompt_includes_the_task_and_target(self):
        # 换一张内容不同的工单，防止把磁盘告警示例写死也能通过测试。
        other = replace(RUN, title="修复导出文件名", criteria="中文文件名可正常下载",
                        repository="report-service", target_branch="release")
        for run in (RUN, other):
            with self.subTest(title=run.title):
                prompt = self.runner._build_prompt(claimed(run))
                for fact in (run.title, run.criteria, run.repository, run.target_branch):
                    self.assertIn(fact, prompt)

    def test_repair_uses_only_failures_for_this_candidate(self):
        run = replace(RUN, version=6, candidate_sha=CANDIDATE.candidate_sha)
        step = replace(EXECUTE, step_id="execute-2")
        prompt = self.runner._build_prompt(claimed(run, step, candidate=CANDIDATE, report=FAILED))
        self.assertIn("20 GiB 仍然误报", prompt)
        self.assertNotIn("19 GiB 正常告警", prompt)

    def test_unrelated_or_inconclusive_report_keeps_the_base_prompt(self):
        run = replace(RUN, version=6, candidate_sha=CANDIDATE.candidate_sha)
        step = replace(EXECUTE, step_id="execute-2")
        base = self.runner._build_prompt(claimed(run, step, candidate=CANDIDATE))
        # 每次只改变一个条件，确认旧版本、其他任务和未得出结论的报告均被忽略。
        for report in (replace(FAILED, candidate_sha="b" * 40),
                       replace(FAILED, run_id=18),
                       replace(FAILED, verdict=Verdict.INCONCLUSIVE)):
            with self.subTest(report=report):
                work = claimed(run, step, candidate=CANDIDATE, report=report)
                self.assertEqual(self.runner._build_prompt(work), base)


class ExecuteTests(RunnerCase):
    def setUp(self):
        super().setUp()
        self.prompt = self.enterContext(patch.object(DefaultWorkflowRunner, "_build_prompt",
                                                     return_value="检查告警边界"))
        self.work = claimed()

    def test_candidate_is_forwarded_with_the_saved_turn(self):
        self.executor.execute.return_value = AgentResult(turn_id="t1", answer="已修改", candidate=CANDIDATE)
        result = self.runner._execute(self.work)
        self.prompt.assert_called_once_with(self.work)
        self.executor.execute.assert_called_once_with(RUN, EXECUTE, prompt="检查告警边界")
        self.assertIs(result.event, WorkflowEvent.PATCH_READY)
        self.assertEqual(result.turn_id, "t1")
        self.assertEqual(result.candidate, CANDIDATE)
        self.verifier.verify.assert_not_called()

    def test_text_or_another_steps_candidate_cannot_start_verification(self):
        for candidate in (None, replace(CANDIDATE, run_id=18), replace(CANDIDATE, step_id="execute-2")):
            with self.subTest(candidate=candidate):
                self.executor.execute.return_value = AgentResult(
                    turn_id="t1", answer="已经提交 " + "a" * 40, candidate=candidate,
                )
                result = self.runner._execute(self.work)
                self.assertIs(result.event, WorkflowEvent.EXECUTION_BLOCKED)
                self.assertEqual(result.turn_id, "t1")
                self.assertIsNone(result.candidate)
                self.assertTrue(result.error)


class VerifyTests(RunnerCase):
    def setUp(self):
        super().setUp()
        self.work = claimed(VERIFYING, VERIFY, candidate=CANDIDATE)

    def tearDown(self):
        self.executor.execute.assert_not_called()
        super().tearDown()

    def test_pass_verifies_exact_candidate_without_new_turn(self):
        self.verifier.verify.return_value = REPORT
        result = self.runner._verify(self.work)
        self.verifier.verify.assert_called_once_with(VERIFYING, CANDIDATE)
        self.assertIs(result.event, WorkflowEvent.VERIFIED)
        self.assertEqual(result.report, REPORT)
        self.assertIsNone(result.turn_id)

    def test_failed_checks_stay_test_failed_even_with_no_retry_left(self):
        # 余额决定状态迁移，不改变测试确实失败的事实。
        self.verifier.verify.return_value = FAILED
        work = claimed(replace(VERIFYING, retries_left=0), VERIFY, candidate=CANDIDATE)
        result = self.runner._verify(work)
        self.assertIs(result.event, WorkflowEvent.TEST_FAILED)
        self.assertEqual(result.report, FAILED)

    def test_inconclusive_preserves_the_report_without_event(self):
        report = replace(REPORT, verdict=Verdict.INCONCLUSIVE, checks=())
        self.verifier.verify.return_value = report
        result = self.runner._verify(self.work)
        self.assertIsNone(result.event)
        self.assertEqual(result.report, report)
        self.assertTrue(result.error)

    def test_missing_or_stale_candidate_never_reaches_verifier(self):
        for candidate in (None, replace(CANDIDATE, candidate_sha="b" * 40), replace(CANDIDATE, run_id=18)):
            with self.subTest(candidate=candidate):
                result = self.runner._verify(claimed(VERIFYING, VERIFY, candidate=candidate))
                self.assertIsNone(result.event)
                self.assertTrue(result.error)
        self.verifier.verify.assert_not_called()

    def test_missing_verifier_pauses(self):
        result = replace(self.runner, verifier=None)._verify(self.work)
        self.assertIsNone(result.event)
        self.assertTrue(result.error)

    def test_unrelated_or_empty_pass_report_cannot_approve(self):
        for report in (replace(REPORT, run_id=18), replace(REPORT, candidate_sha="b" * 40),
                       replace(REPORT, checks=()), replace(REPORT, checks=FAILED.checks)):
            with self.subTest(report=report):
                self.verifier.verify.return_value = report
                result = self.runner._verify(self.work)
                self.assertIsNone(result.event)
                self.assertTrue(result.error)
                self.assertIsNone(result.report)
