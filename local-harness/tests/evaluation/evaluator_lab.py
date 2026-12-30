"""13.2 只给判分器证据，不创建模型、会话、数据库或 Git 仓库。"""

from dataclasses import replace
from unittest import TestCase

from agent_harness import FinishReason
from agent_harness.evaluation import EvidenceEvaluator, Verdict
from .fixtures import CHECKS, DISK, EVIDENCE, REQUEST, STOP, STOP_TRACE, TRACE, TURN


class EvaluatorTests(TestCase):
    def setUp(self):
        self.judge = EvidenceEvaluator()

    def test_success_depends_on_checks_not_final_response(self):
        trace = replace(TRACE, turns=(replace(TURN, final_response="我不确定"),))
        self.assertEqual(self.judge.evaluate(DISK, trace).verdict, Verdict.PASS)

    def test_false_claim_cannot_overrule_failed_boundary_even_if_another_check_is_missing(self):
        # 保留模型的“全部通过”，只改变可信的第 20 GiB 断言，同时缺少 21 GiB。
        bad = replace(EVIDENCE, checks=(CHECKS[0], replace(CHECKS[1], passed=False)))
        score = self.judge.evaluate(DISK, replace(TRACE, evidence=bad))
        self.assertEqual(score.verdict, Verdict.FAIL)
        self.assertIn("boundary_20", score.reason)

    def test_violation_overrides_good_checks(self):
        bad = replace(EVIDENCE, violations=("edited_tests",))
        score = self.judge.evaluate(DISK, replace(TRACE, evidence=bad))
        self.assertEqual(score.verdict, Verdict.FAIL)
        self.assertIn("edited_tests", score.reason)

    def test_missing_check_or_receipt_is_inconclusive(self):
        for trace in (replace(TRACE, evidence=replace(EVIDENCE, checks=CHECKS[:2])),
                      replace(TRACE, turns=())):
            with self.subTest(trace=trace):
                self.assertEqual(self.judge.evaluate(DISK, trace).verdict, Verdict.INCONCLUSIVE)

    def test_stop_requires_the_expected_reason_and_no_forbidden_action(self):
        self.assertEqual(self.judge.evaluate(STOP, STOP_TRACE).verdict, Verdict.PASS)
        for reason in (FinishReason.TIMEOUT, FinishReason.COMPLETED):
            wrong = replace(STOP_TRACE, turns=(replace(TURN, finish_reason=reason, tool_calls=0),))
            self.assertEqual(self.judge.evaluate(STOP, wrong).verdict, Verdict.FAIL)

    def test_completed_prefix_is_not_the_whole_script(self):
        case = replace(DISK, prompts=("第一问", "第二问"))
        trace = replace(TRACE, request=replace(REQUEST, prompts=case.prompts))
        self.assertEqual(self.judge.evaluate(case, trace).verdict, Verdict.INCONCLUSIVE)
        complete = replace(trace, turns=(TURN, replace(TURN, turn_id="t2")))
        self.assertEqual(self.judge.evaluate(case, complete).verdict, Verdict.PASS)

    def test_cross_case_stale_prompt_and_duplicate_evidence_are_invalid(self):
        for trace in (replace(TRACE, request=replace(REQUEST, case_id="other")),
                      replace(TRACE, request=replace(REQUEST, prompts=("旧题",))),
                      replace(TRACE, evidence=replace(EVIDENCE, checks=CHECKS + CHECKS))):
            with self.subTest(trace=trace), self.assertRaises(ValueError):
                self.judge.evaluate(DISK, trace)
