"""纯测试数据。使用虚构费率，不需要账号、历史库、网络或 API 密钥。"""

from decimal import Decimal

from agent_harness_sdk.metering import Charge, Granularity, ModelUsage, Money, PriceRule, UsageBatch

RULE = PriceRule(
    version="demo-1", provider="demo", model="flash", currency="CNY",
    valid_from_ms=1_000, valid_until_ms=5_000,
    input_per_million=Decimal("1"), cache_read_per_million=Decimal("0.02"),
    cache_write_per_million=Decimal("1"), output_per_million=Decimal("4"),
)

# 便于手算的小样本。10 + 2×0.02 + 1 + 2×4 = 19.04，每百万折算为 19 040 纳元。
CALL = ModelUsage(
    # 事件时间 3_000 毫秒按 UTC+08:00 转换。对应的练习价目覆盖第 1 秒到第 5 秒前。
    source_call_id="sdk-A:m1", provider="demo", model="flash", created_at="1970-01-01 08:00:03",
    input_tokens=10, cache_read_tokens=2, cache_write_tokens=1, output_tokens=2, total_tokens=15,
)
PRICE = Charge(price_version="demo-1", money=Money(currency="CNY", cost_amount=19_040))
BATCH = UsageBatch(invocation_id="i1", granularity=Granularity.CALL, expected_count=1, records=(CALL,))
