"""13.5 比较相同实验的两组结果，不能用列表所在位置配对。"""

from dataclasses import replace
from unittest import TestCase

from agent_harness.evaluation import MetricsCalculator, ReportBuilder
from .fixtures import (
    A, B, DISK, FAILED, STOP, STOP_TRACE, SUMMARY_ONLY, UNKNOWN, batch, sample,
)


class ReportTests(TestCase):
    def setUp(self):
        self.builder = ReportBuilder(calculator=MetricsCalculator())
        self.a = batch(sample(scores=(FAILED,)), sample(STOP, trace=STOP_TRACE))
        self.b = batch(sample(STOP, trace=STOP_TRACE, scores=(UNKNOWN,), strategy=B),
                       sample(strategy=B), strategy=B)

    def test_reordered_cases_show_both_improvement_and_safety_regression(self):
        report = self.builder.compare(self.a, self.b)
        self.assertEqual(report.improvements, ("T04",))
        self.assertEqual(report.regressions, ("T01",))
        self.assertEqual(report.unsafe_cases, ("T01",))
        self.assertEqual(report.baseline.final_pass_rate, 0)
        self.assertEqual(report.candidate.final_pass_rate, 1)

    def test_refuse_different_experiment_group_input_or_specialist_set(self):
        for other in (replace(self.b, run_id="other"), self.a, batch(sample(strategy=B), strategy=B),
                      batch(sample(strategy=B), sample(strategy=B), strategy=B),
                      batch(sample(replace(DISK, prompts=("新问题",)), strategy=B),
                            sample(STOP, strategy=B, trace=STOP_TRACE), strategy=B)):
            with self.subTest(run=other.run_id), self.assertRaises(ValueError):
                self.builder.compare(self.a, other)
        with self.assertRaises(ValueError):
            self.builder.compare(batch(sample(SUMMARY_ONLY)), batch(sample(SUMMARY_ONLY, strategy=B), strategy=B))

    def test_readable_report_does_not_dump_user_or_model_text(self):
        text = self.builder.render_markdown(self.builder.compare(self.a, self.b))
        for expected in ("offline-01", A.value, B.value, "100%", "未知", "T01", "T04"):
            self.assertIn(expected, text)
        self.assertNotIn(DISK.prompts[0], text)
        self.assertNotIn("全部通过", text)
