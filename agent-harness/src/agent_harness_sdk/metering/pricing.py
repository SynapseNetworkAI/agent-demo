"""价格按模型、供应商和生效时间版本化。这里不写死任何在线服务的现行单价。"""

import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from ..timestamps import DB_ZONE


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceRule:
    """每个有效期配置基础价。未配置高峰倍率时，使用全天固定价。"""

    version: str              # 此版本对应固定费率、币种与生效窗口，修改费率须另发版本。
    provider: str             # 匹配实际提供服务的计费路由。
    model: str                # 匹配实际计费模型，不按名称前缀猜测。
    currency: str             # 同一规则的四种单价必须同币种。
    valid_from_ms: int        # 生效时刻，Unix 毫秒，包含此时刻。价目边界与用量记录对齐到整秒。
    valid_until_ms: int | None  # 失效时刻，不含此时刻。None 表示无已知结束时间。
    input_per_million: Decimal        # 每百万未缓存输入 Token 的价格，单位为元等主币单位。
    cache_read_per_million: Decimal   # 每百万缓存读取 Token 的价格。
    cache_write_per_million: Decimal  # 每百万缓存写入 Token 的价格。
    output_per_million: Decimal       # 每百万输出 Token 的价格。
    peak_multiplier: Decimal = Decimal("1")  # 高峰价与基础价的比值。

    def at(self, at_ms: int, holidays: frozenset[date]) -> "PriceRule":
        """按 SDK 事件时间选价。周末即使调休上班也属于空闲时段。

        两段高峰时间左闭右开。高峰快照使用独立版本，便于追溯为何同一模型价格不同。
        """
        factor = self.peak_multiplier
        if factor == 1:
            return self
        local = datetime.fromtimestamp(at_ms // 1000, DB_ZONE)
        if (local.weekday() >= 5 or local.date() in holidays
                or not (9 <= local.hour < 12 or 14 <= local.hour < 18)):
            return self
        return replace(self, version=self.version + "-peak", peak_multiplier=Decimal("1"),
                       input_per_million=self.input_per_million * factor,
                       cache_read_per_million=self.cache_read_per_million * factor,
                       cache_write_per_million=self.cache_write_per_million * factor,
                       output_per_million=self.output_per_million * factor)


class PriceCatalog(Protocol):
    """价格来源接口。当前由 TOML 装配内存目录，计算器无需感知配置文件。"""

    def resolve(self, *, provider: str, model: str, at_ms: int) -> PriceRule | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionedPriceCatalog:
    """初始化时校验价目，同一模型的规则使用左闭右开时间区间。"""

    rules: tuple[PriceRule, ...] = ()
    off_peak_dates: frozenset[date] = frozenset()

    def __post_init__(self) -> None:
        versions = set()
        routes: dict[tuple[str, str], list[PriceRule]] = {}
        for rule in self.rules:
            if any(not isinstance(v, str) or not v.strip()
                   for v in (rule.version, rule.provider, rule.model)):
                raise ValueError("价目版本、供应商和模型不能为空")
            factor = rule.peak_multiplier
            if not isinstance(factor, Decimal) or not factor.is_finite() or factor < 1:
                raise ValueError("高峰倍率必须是大于等于 1 的有限十进制数")
            # 自动生成的高峰版本也必须唯一，避免与下一条手工配置冲突。
            names = {rule.version}
            if factor != 1:
                names.add(rule.version + "-peak")
            if versions.intersection(names):
                raise ValueError("价目版本重复")
            versions.update(names)
            if not isinstance(rule.currency, str) or not re.fullmatch(r"[A-Z]{3}", rule.currency):
                raise ValueError("计价币种应为三位大写英文字母")
            for price in (rule.input_per_million, rule.cache_read_per_million,
                          rule.cache_write_per_million, rule.output_per_million):
                if not isinstance(price, Decimal) or not price.is_finite() or price < 0:
                    raise ValueError("每百万 Token 单价必须是有限非负 Decimal")
            start, end = rule.valid_from_ms, rule.valid_until_ms
            if type(start) is not int or (end is not None and (type(end) is not int or end <= start)):
                raise ValueError("价目生效时间区间无效")
            routes.setdefault((rule.provider, rule.model), []).append(rule)
        for rules in routes.values():
            rules.sort(key=lambda r: r.valid_from_ms)
            for previous, current in zip(rules, rules[1:]):
                if previous.valid_until_ms is None or previous.valid_until_ms > current.valid_from_ms:
                    raise ValueError("同一供应商和模型的价目时间重叠")

    def resolve(self, *, provider: str, model: str, at_ms: int) -> PriceRule | None:
        """按 provider、model 和左闭右开的时间范围查唯一规则。

        没有匹配返回 None。重复版本、无效区间、同一模型的重叠窗口、负数或
        非有限单价均为配置错误，抛 ValueError。按调用时刻匹配，不能使用系统当前时间。
        """
        for rule in self.rules:
            if (rule.provider == provider and rule.model == model and rule.valid_from_ms <= at_ms
                    and (rule.valid_until_ms is None or at_ms < rule.valid_until_ms)):
                return rule.at(at_ms, self.off_peak_dates)
        return None
