"""13.4 全部输入为手工给定的成绩，计算指标无需先实现 Runner。"""

from dataclasses import replace
from decimal import Decimal
from unittest import TestCase

from agent_harness import TokenUsage
from agent_harness.evaluation import MetricsCalculator
from .fixtures import (
    B, DISK, EVIDENCE, FAILED, PASSED, STOP, STOP_TRACE, TRACE, TURN, UNKNOWN, batch, sample,
)


class MetricsTests(TestCase):
    def setUp(self):
        self.calc = MetricsCalculator()

    def test_one_retry_is_not_an_extra_task_but_consumes_time_and_cost(self):
        # 两道完成题和一道停止题。每次完成题费用 1，停止题费用 99 不能分摊到交付成本。
        second = sample(replace(DISK, case_id="T10"), scores=(FAILED, PASSED))
        metrics = self.calc.calculate(batch(sample(), second, sample(STOP, trace=STOP_TRACE)))
        self.assertEqual((metrics.complete_cases, metrics.stop_cases, metrics.attempts), (2, 1, 4))
        self.assertEqual((metrics.first_pass_rate, metrics.final_pass_rate), (0.5, 1.0))
        self.assertEqual(metrics.correct_stop_rate, 1.0)
        self.assertEqual(metrics.cost_per_success, Decimal("1.5"))
        self.assertEqual(metrics.mean_duration_ms, 20)  # 四次各 15 毫秒，三道题。
        self.assertEqual((metrics.model_calls, metrics.tool_calls, metrics.total_tokens), (8, 3, 400))

    def test_failed_and_inconclusive_cases_remain_in_denominator(self):
        other = sample(replace(DISK, case_id="T10"), scores=(UNKNOWN,))
        metrics = self.calc.calculate(batch(sample(), other))
        self.assertEqual(metrics.final_pass_rate, 0.5)
        self.assertEqual(metrics.inconclusive_cases, 1)
        self.assertEqual(metrics.cost_per_success, Decimal("2"))
        self.assertIsNone(metrics.correct_stop_rate)
        self.assertIsNone(self.calc.calculate(batch(sample(scores=(FAILED,)))).cost_per_success)

    def test_no_complete_cases_returns_unknown_rates_not_zero(self):
        m = self.calc.calculate(batch(sample(STOP, trace=STOP_TRACE, scores=(FAILED,))))
        self.assertIsNone(m.first_pass_rate)
        self.assertIsNone(m.final_pass_rate)
        self.assertIsNone(m.cost_per_success)
        self.assertEqual(m.correct_stop_rate, 0)

    def test_partial_measurement_does_not_turn_into_a_fake_zero(self):
        trace = replace(TRACE, turns=(replace(TURN, usage=None, duration_ms=None),),
                        evidence=replace(EVIDENCE, cost=None, summary_calls=None))
        m = self.calc.calculate(batch(sample(), sample(replace(DISK, case_id="T10"), trace=trace)))
        self.assertEqual(m.final_pass_rate, 1)
        for value in (m.total_tokens, m.mean_duration_ms, m.cost_per_success, m.summary_calls, m.summary_tokens):
            self.assertIsNone(value)

    def test_summary_is_a_subset_of_sdk_tokens(self):
        usage = TokenUsage(input_tokens=25, output_tokens=5, total_tokens=30)
        evidence = replace(EVIDENCE, summary_calls=1, summary_usage=usage, cost=Decimal("0"))
        trace = replace(TRACE, evidence=evidence)
        m = self.calc.calculate(batch(sample(strategy=B, trace=trace), strategy=B))
        self.assertEqual((m.summary_calls, m.summary_tokens, m.total_tokens), (1, 30, 100))
        self.assertEqual(m.cost_per_success, Decimal("0"))

    def test_corrupt_groups_cannot_inflate_success_rate(self):
        first = sample()
        for run in (batch(), batch(first, first), batch(sample(strategy=B)),
                    batch(replace(first, attempts=())), batch(replace(first, attempts=first.attempts * 2))):
            with self.subTest(rows=len(run.results)), self.assertRaises(ValueError):
                self.calc.calculate(run)
