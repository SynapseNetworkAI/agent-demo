"""13.4。按日志统计全部尝试，包含收费失败、免费失败、重试和丢失用量。"""

import unittest
from dataclasses import replace
from unittest.mock import create_autospec

from agent_harness_sdk.metering import Money, UsageConflict
from agent_workflow.metering import (
    AttemptUsage, CostSummary, Coverage, PricingStatus, TaskCostReporter, TaskUsageReader, UsageStatus,
)
from agent_workflow.workflow.domain.entities import AttemptStatus, StepPurpose
from tests.metering.fixtures import BATCH, CALL, PRICE

PAID = replace(BATCH, records=(replace(CALL, charge=PRICE),))
FIRST = AttemptUsage(step_id="execute-1", purpose=StepPurpose.DEVELOP, invocation_id="i1",
                     attempt_no=1, status=AttemptStatus.FAILED, batch=PAID)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.store = create_autospec(TaskUsageReader, instance=True)
        self.reporter = TaskCostReporter(store=self.store)

    def test_no_evidence_and_confirmed_zero_differ(self):
        """没有采集证据时报告未知，已确认没有模型调用时可报告完整的零用量。"""
        for attempts in ((), (replace(FIRST, batch=None),),
                         (replace(FIRST, batch=replace(BATCH, expected_count=None, records=())),)):
            self.assertEqual(self.reporter.summarize(attempts).coverage, Coverage.UNKNOWN)
        empty = replace(BATCH, expected_count=0, records=())
        summary = self.reporter.summarize((replace(FIRST, batch=empty),))
        self.assertEqual(summary, CostSummary(coverage=Coverage.COMPLETE, attempt_count=1,
                                             usage_status=UsageStatus.COMPLETE, collected_attempts=1,
                                             pricing_status=PricingStatus.UNKNOWN, priced_records=0,
                                             missing_breakdown_records=0,
                                             complete_attempts=1, record_count=0, call_records=0,
                                             unpriced_records=0, known_tokens=0,
                                             known_costs=()))

    def test_unpriced_or_incomplete_keeps_known_usage(self):
        """存在漏采或未计价记录时仍显示可信 Token 和已知费用，不能宣称全部统计完成。"""
        for batch in (BATCH, replace(PAID, expected_count=2), replace(PAID, expected_count=None)):
            summary = self.reporter.summarize((replace(FIRST, batch=batch),))
            self.assertEqual((summary.coverage, summary.known_tokens, summary.complete_attempts),
                             (Coverage.PARTIAL, 15, 0))
            self.assertEqual(summary.known_costs, () if batch is BATCH else (PRICE.money,))

    def test_retry_keeps_failed_attempt_and_separates_currencies(self):
        """失败后重试仍计入首次消耗，任务和步骤按币种分别汇总费用。"""
        usd = Money(currency="USD", cost_amount=100)
        call = replace(CALL, charge=replace(PRICE, price_version="usd-1", money=usd))
        retry = replace(FIRST, invocation_id="i2", attempt_no=2, status=AttemptStatus.COMPLETED,
                        batch=replace(PAID, invocation_id="i2", records=(call,)))
        self.store.load_task.return_value = (FIRST, retry)
        report = self.reporter.for_task(2)
        self.store.load_task.assert_called_once_with(2)
        self.assertEqual(report.run_id, 2)
        step, = report.steps
        self.assertEqual((step.step_id, step.purpose, step.summary),
                         ("execute-1", StepPurpose.DEVELOP, report.summary))
        self.assertEqual(report.summary, CostSummary(coverage=Coverage.COMPLETE, attempt_count=2,
                                                    usage_status=UsageStatus.COMPLETE, collected_attempts=2,
                                                    pricing_status=PricingStatus.PRICED, priced_records=2,
                                                    missing_breakdown_records=0,
                                                    complete_attempts=2, record_count=2,
                                                    call_records=2, unpriced_records=0,
                                                    known_tokens=30, known_costs=(PRICE.money, usd)))

    def test_three_steps_only_repair_has_usage(self):
        """开发、补测试和修复中只有修复收到回执时保留全部步骤，并标出采集缺口。"""
        # 复习案例。仅保留三步的数量关系。17 条合计 467 479 Token，费率为虚构练习价。
        develop = replace(FIRST, status=AttemptStatus.COMPLETED, batch=None)
        tests = replace(develop, step_id="execute-2", purpose=StepPurpose.WRITE_TESTS, invocation_id="i2")
        # 用 16 条小消息和一条余量模拟分布。各条金额由测试给定，报告无需再次查价。
        small = replace(CALL, input_tokens=11, cache_write_tokens=0, charge=PRICE)
        rows = tuple(replace(small, source_call_id=f"sdk-A:m{i}") for i in range(16))
        remainder = replace(CALL, source_call_id="sdk-A:m16", input_tokens=26_257,
                            cache_read_tokens=431_968, cache_write_tokens=0, output_tokens=9_014,
                            total_tokens=467_239, charge=replace(PRICE, money=Money(
                                currency="CNY", cost_amount=70_952_360)))
        repair = replace(develop, step_id="execute-3", purpose=StepPurpose.REPAIR, invocation_id="i3",
                         batch=replace(PAID, invocation_id="i3", records=(*rows, remainder), expected_count=17))
        self.store.load_task.return_value = (develop, tests, repair)
        report = self.reporter.for_task(2)
        self.assertEqual([s.step_id for s in report.steps], ["execute-1", "execute-2", "execute-3"])
        self.assertEqual(report.summary, CostSummary(
            coverage=Coverage.PARTIAL, attempt_count=3, complete_attempts=1, record_count=17,
            usage_status=UsageStatus.PARTIAL, collected_attempts=1,
            pricing_status=PricingStatus.PRICED, priced_records=17, missing_breakdown_records=0,
            call_records=17, unpriced_records=0, known_tokens=467_479,
            known_costs=(Money(currency="CNY", cost_amount=71_257_000),)))

    def test_duplicate_or_mismatched_attempt_is_rejected(self):
        """执行尝试重复或回执归属不符时拒绝汇总，防止重复计费或串入其他调用。"""
        for attempts in ((FIRST, FIRST), (replace(FIRST, invocation_id="i2"),)):
            with self.assertRaises(UsageConflict):
                self.reporter.summarize(attempts)

    def test_read_failure_is_not_a_zero_cost_task(self):
        """成本明细读取异常时向上抛出原错误，不能把数据库故障显示为零成本。"""
        self.store.load_task.side_effect = OSError("无法读取")
        with self.assertRaisesRegex(OSError, "无法读取"):
            self.reporter.for_task(2)
