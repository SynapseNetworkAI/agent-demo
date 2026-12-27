"""无需实现即可运行的契约测试。这里不把抛出 NotImplementedError 当作通过条件。"""

from dataclasses import FrozenInstanceError, fields
from inspect import signature
from unittest import TestCase

from agent_harness import RunResult
from agent_harness.config.settings import ContextConfig
from agent_harness.evaluation import (
    AttemptExecutor, EvaluationDataset, EvaluationRunner, Evaluator, Evidence, EvidenceEvaluator,
    HarnessExecutor, Strategy,
)
from .fixtures import A, DISK, HISTORY, REQUEST, TRACE


class ContractTests(TestCase):
    def test_strategies_are_valid_harness_config_values(self):
        self.assertEqual({s.value for s in Strategy}, {"sliding_window", "summary"})
        for strategy in Strategy:
            self.assertEqual(ContextConfig(strategy=strategy.value).strategy, strategy.value)

    def test_public_request_excludes_private_scoring_rules(self):
        self.assertEqual({f.name for f in fields(REQUEST)},
                         {"run_id", "strategy", "case_id", "attempt_no", "prompts"})
        self.assertEqual(REQUEST.prompts, DISK.prompts)
        self.assertIsInstance(TRACE.turns[0], RunResult)

    def test_experiment_snapshot_cannot_be_overwritten_by_the_other_group(self):
        with self.assertRaises(FrozenInstanceError):
            REQUEST.attempt_no = 2
        self.assertIsInstance(HISTORY.prompts, tuple)
        self.assertEqual(len(HISTORY.prompts), 8)
        self.assertNotIn("比较符", HISTORY.prompts[-1])

    def test_unobserved_usage_and_cost_are_not_zero(self):
        evidence = Evidence(checks=())
        self.assertIsNone(evidence.cost)
        self.assertIsNone(evidence.summary_calls)
        self.assertIsNone(evidence.summary_usage)
        self.assertFalse(evidence.retryable)

    def test_public_signatures_accept_the_same_calls_as_their_protocols(self):
        for kind in (AttemptExecutor, HarnessExecutor):
            signature(kind.execute).bind(None, request=REQUEST)
        for kind in (Evaluator, EvidenceEvaluator):
            signature(kind.evaluate).bind(None, case=DISK, trace=TRACE)
        data = EvaluationDataset(cases=(DISK,))
        signature(EvaluationRunner.run).bind(None, data, run_id="demo", strategy=A)
        with self.assertRaises(TypeError):
            signature(EvaluationRunner.run).bind(None, data, "demo", A)
