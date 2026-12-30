"""13.3。用虚构单价验证生效区间、费用单位、精度与缺失信息。"""

import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import create_autospec

from agent_harness_sdk.metering import CostCalculator, PriceCatalog, VersionedPriceCatalog
from tests.metering.fixtures import CALL, PRICE, RULE


class CatalogTests(unittest.TestCase):
    def test_time_window_and_exact_routing(self):
        """只按供应商、模型和调用发生时间匹配有效价目，相似模型名称不能混用价格。"""
        later = replace(RULE, version="demo-2", valid_from_ms=5_000, valid_until_ms=None)
        catalog = VersionedPriceCatalog(rules=(later, RULE))
        for when, expected in ((999, None), (1_000, RULE), (4_999, RULE), (5_000, later)):
            with self.subTest(when=when):
                self.assertEqual(catalog.resolve(provider="demo", model="flash", at_ms=when), expected)
        self.assertIsNone(catalog.resolve(provider="other", model="flash", at_ms=3_000))
        self.assertIsNone(catalog.resolve(provider="demo", model="flash-v2", at_ms=3_000))

    def test_conflicts_and_invalid_prices_are_configuration_errors(self):
        """价目生效时间冲突或单价不合法时拒绝加载配置，避免同一笔调用出现多个报价。"""
        # 每组只触发一类错误，避免重叠窗口掩盖非法费率。
        for rules in ((RULE, replace(RULE, version="overlap")),
                      (RULE, replace(RULE, valid_from_ms=5_000, valid_until_ms=None)),
                      (replace(RULE, valid_until_ms=999),),
                      (replace(RULE, input_per_million=Decimal("-1")),),
                      (replace(RULE, output_per_million=Decimal("NaN")),)):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                VersionedPriceCatalog(rules=rules).resolve(
                    provider="demo", model="flash", at_ms=3_000)


class QuoteTests(unittest.TestCase):
    def setUp(self):
        self.catalog = create_autospec(PriceCatalog, instance=True)
        self.catalog.resolve.return_value = RULE
        self.calculator = CostCalculator(catalog=self.catalog)

    def test_four_prices_applied_once(self):
        """一次模型请求只查一次价目，分别计算未缓存输入、缓存读取、缓存写入和输出费用。"""
        self.assertEqual(self.calculator.quote(CALL), PRICE)
        self.catalog.resolve.assert_called_once_with(provider="demo", model="flash", at_ms=3_000)

    def test_cache_reads_retain_small_amounts(self):
        """少量缓存读取产生的微小费用也要保留，不能因显示精度提前归零。"""
        tiny = replace(CALL, input_tokens=0, cache_read_tokens=1, cache_write_tokens=0,
                       output_tokens=0, total_tokens=1)
        self.assertEqual(self.calculator.quote(tiny).money.cost_amount, 20)

    def test_round_half_up_once_after_sum(self):
        """各分项先精确相加，最后统一四舍五入，避免逐项取整造成累计误差。"""
        # 两项各为 0.25 纳元，合起来半个纳元，应舍入为 1。
        self.catalog.resolve.return_value = replace(
            RULE, input_per_million=Decimal("0.00025"), output_per_million=Decimal("0.00025"))
        tiny = replace(CALL, input_tokens=1, cache_read_tokens=0, cache_write_tokens=0,
                       output_tokens=1, total_tokens=2)
        self.assertEqual(self.calculator.quote(tiny).money.cost_amount, 1)

    def test_missing_breakdown_or_rule_is_not_free(self):
        """输入拆分不完整或没有匹配的价目时保留未计价状态，不能按零元记录。"""
        turn = replace(CALL, source_call_id="@turn", input_tokens=None,
                       cache_read_tokens=None, cache_write_tokens=None)
        self.assertIsNone(self.calculator.quote(turn))
        self.catalog.resolve.return_value = None
        self.assertIsNone(self.calculator.quote(CALL))

    def test_old_quote_keeps_its_original_price(self):
        """已定价的历史记录继续保留原报价，再次汇总时不重新查询价格。"""
        self.assertEqual(self.calculator.quote(replace(CALL, charge=PRICE)), PRICE)
        self.catalog.resolve.assert_not_called()

    def test_invalid_usage_or_unavailable_catalog(self):
        """用量非法或价目服务不可用时向调用方报告错误，避免将故障当作没有费用。"""
        with self.assertRaises(ValueError):
            self.calculator.quote(replace(CALL, total_tokens=99))
        self.catalog.resolve.side_effect = OSError("价目不可用")
        with self.assertRaisesRegex(OSError, "价目不可用"):
            self.calculator.quote(CALL)
