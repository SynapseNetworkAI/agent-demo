"""单条用量的计价边界。只做单位换算和价格匹配，不写库，不查询执行记录。"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, localcontext

from .models import Charge, ModelUsage, Money
from .pricing import PriceCatalog


@dataclass(frozen=True, slots=True, kw_only=True)
class CostCalculator:
    """注入目录，保证历史重算可以指定原始价格版本。"""

    catalog: PriceCatalog

    def quote(self, usage: ModelUsage) -> Charge | None:
        """返回本条用量的估算金额。已有 charge 的回执保留原价，不重复查价。

        查价使用 usage.created_at_ms，按事件发生的整秒匹配版本。不能传日期字符串。
        四种互斥用量分别乘对应的每百万单价。使用 Decimal，在合计后统一转换成
        十亿分之一货币单位，最终按 ROUND_HALF_UP 舍入一次。不要把 total_tokens
        又当作第五项。找不到价格或缺少缓存拆分时返回 None。负用量、布尔值、
        部分缺项或总数不一致应抛 ValueError。价格服务异常保留原始原因向上传播。
        """
        usage.validate()
        if usage.charge is not None:
            return usage.charge
        if usage.input_tokens is None or usage.cache_read_tokens is None or usage.cache_write_tokens is None:
            return None
        rule = self.catalog.resolve(provider=usage.provider, model=usage.model, at_ms=usage.created_at_ms)
        if rule is None:
            return None
        # 每百万主币单价 × Token 数 × 10^9 / 10^6，等价于乘 1000 得到整数纳单位。
        with localcontext() as context:
            context.prec = 50
            subtotal = (usage.input_tokens * rule.input_per_million
                        + usage.cache_read_tokens * rule.cache_read_per_million
                        + usage.cache_write_tokens * rule.cache_write_per_million
                        + usage.output_tokens * rule.output_per_million)
            amount = int((subtotal * 1000).to_integral_value(rounding=ROUND_HALF_UP))
        return Charge(price_version=rule.version, money=Money(currency=rule.currency, cost_amount=amount))
