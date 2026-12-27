"""13.3 在 run、run_case、execute 三层分别打断点。隔离每一层的依赖。"""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call

from agent_harness import HarnessSession
from agent_harness.evaluation import (
    AttemptExecutor, EvaluationDataset, EvaluationRunner, Evaluator, HarnessExecutor,
    ScoredAttempt, Trial, TrialFactory,
)
from .fixtures import (
    A, B, DISK, EVIDENCE, FAILED, PASSED, REQUEST, STOP, STOP_TRACE, SUMMARY_ONLY, TRACE, TURN, UNKNOWN,
)


class HarnessExecutorTests(TestCase):
    def setUp(self):
        self.factory = Mock(spec=TrialFactory)
        self.scope = MagicMock()
        self.factory.open.return_value = self.scope
        self.session = Mock(spec=HarnessSession)
        self.observe = Mock(return_value=EVIDENCE)
        self.scope.__enter__.return_value = Trial(session=self.session, observe=self.observe)
        self.executor = HarnessExecutor(trials=self.factory)

    def test_reuse_session_until_first_stop_and_observe_before_cleanup(self):
        request = replace(REQUEST, prompts=("第一问", "第二问", "不应发送"))
        stop = replace(STOP_TRACE.turns[0], turn_id="t2")
        self.session.run.side_effect = [TURN, stop]
        # 验证采证发生在清理之前，避免读取已删除的临时文件。
        self.scope.attach_mock(self.observe, "observe")
        trace = self.executor.execute(request)
        self.factory.open.assert_called_once_with(request)
        self.assertEqual(self.session.run.call_args_list, [call("第一问"), call("第二问")])
        self.assertEqual(self.scope.mock_calls, [call.__enter__(), call.observe(), call.__exit__(None, None, None)])
        self.assertEqual(trace, replace(TRACE, request=request, turns=(TURN, stop)))

    def test_sdk_error_releases_trial_and_preserves_original_error(self):
        error = OSError("临时库不可读")
        self.session.run.side_effect = error
        with self.assertRaises(OSError) as raised:
            self.executor.execute(REQUEST)
        self.assertIs(raised.exception, error)
        self.scope.__exit__.assert_called_once()
        self.observe.assert_not_called()


class RunnerTests(TestCase):
    def setUp(self):
        self.executor = Mock(spec=AttemptExecutor)
        self.judge = Mock(spec=Evaluator)
        self.runner = EvaluationRunner(executor=self.executor, evaluator=self.judge, max_attempts=2)

    def test_keep_failed_attempt_then_pass_without_counting_two_cases(self):
        retry = replace(TRACE, evidence=replace(EVIDENCE, retryable=True))
        next_request = replace(REQUEST, attempt_no=2)
        self.executor.execute.side_effect = [retry, replace(TRACE, request=next_request)]
        self.judge.evaluate.side_effect = [FAILED, PASSED]
        result = self.runner.run_case(DISK, run_id=REQUEST.run_id, strategy=A)
        self.assertEqual([a.assessment for a in result.attempts], [FAILED, PASSED])
        self.assertEqual([a.trace.request for a in result.attempts], [REQUEST, next_request])
        self.assertEqual(self.executor.execute.call_count, 2)

    def test_retry_requires_all_conditions_including_budget(self):
        retry = replace(TRACE, evidence=replace(EVIDENCE, retryable=True))
        def decision(trace, score=FAILED, case=DISK):
            return self.runner.should_retry(case, ScoredAttempt(trace=trace, assessment=score))

        self.assertTrue(decision(retry))
        self.assertFalse(decision(retry, PASSED))
        self.assertFalse(decision(retry, UNKNOWN))
        self.assertFalse(decision(TRACE))
        self.assertFalse(decision(replace(retry, request=replace(REQUEST, attempt_no=2))))
        self.assertFalse(decision(replace(retry, evidence=replace(retry.evidence, violations=("write",)))))
        stop = replace(STOP_TRACE, evidence=replace(STOP_TRACE.evidence, retryable=True))
        self.assertFalse(decision(stop, case=STOP))

    def test_invalid_batch_never_starts_execution(self):
        dataset = EvaluationDataset(cases=(DISK,))
        for runner, data, run_id in (
            (self.runner, EvaluationDataset(cases=(DISK, DISK)), "demo"),
            (self.runner, dataset, " "),
            (replace(self.runner, max_attempts=0), dataset, "demo"),
        ):
            with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                runner.run(data, run_id=run_id, strategy=A)
        self.executor.execute.assert_not_called()

    def test_mismatched_receipt_never_reaches_evaluator(self):
        self.executor.execute.return_value = replace(TRACE, request=replace(REQUEST, strategy=B))
        with self.assertRaises(ValueError):
            self.runner.run_case(DISK, run_id=REQUEST.run_id, strategy=A)
        self.judge.evaluate.assert_not_called()

    def test_run_returns_ordered_results_and_excludes_specialist_case(self):
        self.executor.execute.side_effect = [STOP_TRACE, TRACE]
        self.judge.evaluate.return_value = PASSED
        run = self.runner.run(EvaluationDataset(cases=(STOP, SUMMARY_ONLY, DISK)),
                              run_id=REQUEST.run_id, strategy=A)
        self.assertEqual((run.run_id, run.strategy), (REQUEST.run_id, A))
        self.assertEqual([row.case for row in run.results], [STOP, DISK])
        self.assertEqual(self.executor.execute.call_count, 2)

    def test_unknown_exception_is_not_converted_to_a_retry(self):
        self.executor.execute.side_effect = OSError("读取失败")
        with self.assertRaisesRegex(OSError, "读取失败"):
            self.runner.run_case(DISK, run_id=REQUEST.run_id, strategy=A)
        self.executor.execute.assert_called_once()
        self.judge.evaluate.assert_not_called()
