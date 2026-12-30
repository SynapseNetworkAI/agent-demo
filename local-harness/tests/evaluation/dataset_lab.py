"""13.1 第一处断点放在 EvaluationDataset.validate。先跑第一条，再验证非法数据。"""

from dataclasses import replace
from unittest import TestCase

from agent_harness import FinishReason
from agent_harness.evaluation import EvaluationDataset
from .fixtures import A, B, DISK, HISTORY, STOP, SUMMARY_ONLY


class DatasetTests(TestCase):
    def test_valid_dataset(self):
        dataset = EvaluationDataset(cases=(DISK, STOP))
        self.assertIsNone(dataset.validate())

    def test_invalid_case_fails_before_filtering_or_running(self):
        for invalid in (
            (), (DISK, DISK), (replace(DISK, case_id=" "),),
            (replace(DISK, prompts=()),), (replace(DISK, prompts=("有效", " ")),),
            (replace(DISK, required_checks=()),), (replace(DISK, required_checks=(" ",)),),
            (replace(DISK, required_checks=("x", "x")),),
            (replace(STOP, expected_stop=None),), (replace(STOP, expected_stop=FinishReason.COMPLETED),),
            (replace(DISK, expected_stop=FinishReason.MAX_STEPS),),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                EvaluationDataset(cases=invalid).validate()

    def test_specialist_case_never_changes_paired_denominators(self):
        dataset = EvaluationDataset(cases=(HISTORY, SUMMARY_ONLY, DISK))
        self.assertEqual(dataset.select(A), (HISTORY, DISK))
        self.assertEqual(dataset.select(B), (HISTORY, DISK))
        self.assertEqual(dataset.select(A, paired_only=False), (HISTORY, DISK))
        self.assertEqual(dataset.select(B, paired_only=False), dataset.cases)

    def test_empty_selection_or_invalid_excluded_case_is_rejected(self):
        with self.assertRaises(ValueError):
            EvaluationDataset(cases=(SUMMARY_ONLY,)).select(A)
        with self.assertRaises(ValueError):
            EvaluationDataset(cases=(DISK, replace(SUMMARY_ONLY, prompts=()))).select(A)
