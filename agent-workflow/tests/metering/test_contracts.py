"""检查数据契约和日期往返。行为测试与本模块一同纳入默认回归。"""

import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import create_autospec

from agent_workflow.db_time import db_time
from agent_harness_sdk.metering import Granularity, PriceCatalog, UsageAdapter
from agent_workflow.metering import AttemptUsage, Coverage, TaskUsageReader
from agent_workflow.workflow.domain.entities import AttemptStatus, StepPurpose
from tests.metering.fixtures import BATCH, CALL, PRICE


class MeteringContracts(unittest.TestCase):
    def test_created_at_matches_sqlite_and_keeps_the_price_lookup_time(self):
        """模型调用时间采用数据库可读格式，转换回毫秒仍能按原发生时间匹配价格。"""
        # 输入和数据库使用同一串东八区文本。毫秒尾数在转换到秒时舍去。
        usage = replace(CALL, created_at=db_time(1_798_274_599_987))
        usage.validate()
        self.assertEqual(usage.created_at, "2026-12-26 16:43:19")
        self.assertEqual(usage.created_at_ms, 1_798_274_599_000)

    def test_created_at_requires_a_real_date_in_exact_format(self):
        """无效日历日期或格式不符的调用时间必须被拒绝，避免匹配到错误价格区间。"""
        for value in (None, True, 1_798_274_599_000, "2026-02-29 16:43:19",
                      "2026-12-26T16:43:19", "2026-12-26 16:43:19.000",
                      "2026-12-26 16:43:19+08:00", "2026-12-26", "2026-12-26 24:00:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "created_at"):
                replace(CALL, created_at=value).validate()

    def test_pricing_keeps_original_receipt(self):
        """为回执附加价格时生成新对象，原始采集数据仍保持未计价。"""
        with self.assertRaises(FrozenInstanceError):
            CALL.charge = PRICE
        priced = replace(CALL, charge=PRICE)
        self.assertIsNone(BATCH.records[0].charge)
        self.assertEqual(priced.charge.money.cost_amount, 19_040)

    def test_missing_and_confirmed_empty_are_distinct(self):
        """尚未收到任何回执与已确认零次调用分别表示，不能将缺失数据视作零成本。"""
        attempt = AttemptUsage(step_id="execute-1", purpose=StepPurpose.DEVELOP,
                               invocation_id="i1", attempt_no=1, status=AttemptStatus.FAILED, batch=None)
        zero = replace(attempt, batch=replace(BATCH, expected_count=0, records=()))
        self.assertIsNone(attempt.batch)
        self.assertEqual(zero.batch.expected_count, 0)
        self.assertEqual(set(Granularity), {"CALL", "TURN"})
        self.assertEqual(set(Coverage), {"COMPLETE", "PARTIAL", "UNKNOWN"})

    def test_interfaces_require_explicit_identity_and_price_time(self):
        """调用适配器、查询价格时必须明确提供归属或计价时间，避免误用默认值。"""
        # 明确要求调用方提供 invocation_id 和调用时刻，避免从旧会话猜归属、按今天计价。
        with self.assertRaises(TypeError):
            create_autospec(UsageAdapter, instance=True).extract(object())
        with self.assertRaises(TypeError):
            create_autospec(PriceCatalog, instance=True).resolve(provider="demo", model="flash")
        with self.assertRaises(TypeError):
            create_autospec(TaskUsageReader, instance=True).load_task()
