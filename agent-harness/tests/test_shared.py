"""公共能力单独回归，无需 Workflow、数据库、模型密钥和网络。"""

import unittest
from decimal import Decimal

from agent_harness_sdk.metering import (
    CostCalculator, Granularity, ModelUsage, PriceRule, UsageBatch,
    UsageConflict, VersionedPriceCatalog,
)


class MeteringTests(unittest.TestCase):
    def setUp(self):
        # 教学费率，方便手算。一次请求的四类 Token 已互斥。
        self.usage = ModelUsage(
            source_call_id="reply-1", provider="example", model="demo",
            created_at="2026-12-26 16:43:19", input_tokens=10, cache_read_tokens=4,
            cache_write_tokens=0, output_tokens=2, total_tokens=16,
        )

    def test_quote_and_unknown_price(self):
        """两端都按事件时刻查价，未知费率不能算成免费。"""
        rule = PriceRule(
            version="demo-v1", provider="example", model="demo", currency="CNY",
            valid_from_ms=0, valid_until_ms=None, input_per_million=Decimal("1"),
            cache_read_per_million=Decimal("0.5"), cache_write_per_million=Decimal("1"),
            output_per_million=Decimal("3"),
        )
        def quote(rules):
            return CostCalculator(catalog=VersionedPriceCatalog(rules=rules)).quote(self.usage)

        self.assertEqual(quote((rule,)).money.cost_amount, 18_000)
        self.assertIsNone(quote(()))

    def test_duplicate_response_in_batch(self):
        """同一模型响应被采集两次时阻止重复计费。"""
        batch = UsageBatch(invocation_id="try-1", granularity=Granularity.CALL,
                           expected_count=None, records=(self.usage, self.usage))
        with self.assertRaises(UsageConflict):
            batch.validate()
