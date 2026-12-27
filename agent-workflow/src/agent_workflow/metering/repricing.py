"""离线补价。仅读取执行时已经保存的用量，绝不启动 SDK 或重跑工作流。"""

from collections import Counter
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol

from .calculator import CostCalculator
from .models import ModelUsage, Money


class PricingGap(StrEnum):
    NO_PRICE = "NO_PRICE"  # 当前目录找不到该供应商、模型和调用时刻的有效费率。
    MISSING_BREAKDOWN = "MISSING_BREAKDOWN"  # 整轮汇总缺少输入拆分，补充价目也无法估算。


@dataclass(frozen=True, slots=True)
class GapSummary:
    provider: str
    model: str
    reason: PricingGap
    count: int


@dataclass(frozen=True, slots=True)
class RepricingResult:
    """金额是本次扫描匹配到的增量估算。发生竞争时，实际新写入行数可能小于匹配数。"""

    unpriced: int
    matched: int
    updated: int
    matched_costs: tuple[Money, ...]
    gaps: tuple[GapSummary, ...]


class RepricingStore(Protocol):
    """每项通过 invocation_id 和 ModelUsage.source_call_id 共同定位原调用。"""

    def unpriced(self, run_id: int | None) -> tuple[tuple[str, ModelUsage], ...]: ...

    def apply_prices(self, items: tuple[tuple[str, ModelUsage], ...]) -> int: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RepricingService:
    store: RepricingStore
    calculator: CostCalculator

    def run(self, *, run_id: int | None = None, apply: bool = False) -> RepricingResult:
        """默认只读预览。查价与新请求使用同一计算器，以每条用量的事件时间选价。

        对无法确定的金额只按原因归组，不伪造零元记录。全部报价成功后才提交可计价
        的明细。中途发生数据错误或查价异常，本次不落库。并发新增的行由下次扫描处理。
        """
        pending = self.store.unpriced(run_id)
        quotes = []
        gaps: Counter[tuple[str, str, PricingGap]] = Counter()
        costs: Counter[str] = Counter()
        for invocation, item in pending:
            charge = self.calculator.quote(item)
            if charge is None:
                reason = PricingGap.MISSING_BREAKDOWN if item.input_tokens is None else PricingGap.NO_PRICE
                gaps[item.provider, item.model, reason] += 1
                continue
            quotes.append((invocation, replace(item, charge=charge)))
            costs[charge.money.currency] += charge.money.cost_amount

        updated = self.store.apply_prices(tuple(quotes)) if apply else 0
        return RepricingResult(
            unpriced=len(pending), matched=len(quotes), updated=updated,
            matched_costs=tuple(Money(currency=k, cost_amount=v) for k, v in sorted(costs.items())),
            gaps=tuple(GapSummary(*key, n) for key, n in sorted(gaps.items())),
        )
