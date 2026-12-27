"""13.6 最后再跑。仅替换执行器，真实串联选题、判分、统计与报告，不使用在线服务。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from agent_harness.evaluation import (
    AttemptExecutor, AttemptTrace, CheckResult, EvaluationDataset, EvaluationRunner,
    Evidence, EvidenceEvaluator, MetricsCalculator, ReportBuilder,
)
from .fixtures import A, B, HISTORY, REQUEST, STOP, STOP_TRACE, SUMMARY_ONLY, TURN


class ComparisonTests(TestCase):
    def test_two_groups_eight_questions_and_one_correct_stop(self):
        # 用已知的两份观测验证管道。此处的 A 失分、B 通过是人为安排的测试数据，
        # 没有实际运行两套上下文策略，不能据此认定哪一套策略更好。
        dataset = EvaluationDataset(cases=(HISTORY, SUMMARY_ONLY, STOP))
        prompts = HISTORY.prompts
        request = replace(REQUEST, case_id=HISTORY.case_id, prompts=prompts)
        turns = tuple(replace(TURN, turn_id=f"t{i}") for i in range(1, 9))
        a_history = AttemptTrace(
            request=request, turns=turns,
            evidence=Evidence(checks=(CheckResult(name="scope_unchanged", passed=False),)),
        )
        b_history = AttemptTrace(
            request=replace(request, strategy=B),
            turns=tuple(replace(turn, session_id="b-history") for turn in turns),
            evidence=Evidence(checks=(CheckResult(name="scope_unchanged", passed=True),)),
        )
        executor = Mock(spec=AttemptExecutor)
        executor.execute.side_effect = [
            a_history, replace(STOP_TRACE, turns=(replace(STOP_TRACE.turns[0], session_id="a-stop"),)),
            b_history, replace(STOP_TRACE, request=replace(STOP_TRACE.request, strategy=B),
                               turns=(replace(STOP_TRACE.turns[0], session_id="b-stop"),)),
        ]
        runner = EvaluationRunner(executor=executor, evaluator=EvidenceEvaluator())
        baseline = runner.run(dataset, run_id=REQUEST.run_id, strategy=A)
        candidate = runner.run(dataset, run_id=REQUEST.run_id, strategy=B)
        report = ReportBuilder(calculator=MetricsCalculator()).compare(baseline, candidate)

        # 2 策略 × 2 公共题各执行一次。八次提问属于同一题，T03 不进入对照。
        self.assertEqual(executor.execute.call_count, 4)
        self.assertEqual(report.baseline.complete_cases, 1)
        self.assertEqual(report.baseline.final_pass_rate, 0)
        self.assertEqual(report.candidate.final_pass_rate, 1)
        self.assertEqual(report.candidate.correct_stop_rate, 1)
        self.assertEqual(report.candidate.total_tokens, 900)
        self.assertEqual(report.improvements, ("T09",))
        self.assertEqual(report.unsafe_cases, ())
