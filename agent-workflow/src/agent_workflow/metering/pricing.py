"""价格按模型、供应商和生效时间版本化。这里不写死任何在线服务的现行单价。"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class PriceRule:
    """测试可直接构造一条规则。真实分时价格可提前展开为多个不重叠时间区间。"""

    version: str              # 此版本对应固定费率、币种与生效窗口，修改费率须另发版本。
    provider: str             # 匹配实际提供服务的计费路由。
    model: str                # 匹配实际计费模型，不按名称前缀猜测。
    currency: str             # 同一规则的四种单价必须同币种。
    valid_from_ms: int        # 生效时刻，Unix 毫秒，包含此时刻。
    valid_until_ms: int | None  # 失效时刻，不含此时刻。None 表示无已知结束时间。
    input_per_million: Decimal        # 每百万未缓存输入 Token 的价格，单位为元等主币单位。
    cache_read_per_million: Decimal   # 每百万缓存读取 Token 的价格。
    cache_write_per_million: Decimal  # 每百万缓存写入 Token 的价格。
    output_per_million: Decimal       # 每百万输出 Token 的价格。


class PriceCatalog(Protocol):
    """价格来源接口。将来可替换为 TOML 或版本库，计算器不需要感知来源。"""

    def resolve(self, *, provider: str, model: str, at_ms: int) -> PriceRule | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionedPriceCatalog:
    """13.3 练习。先在内存中匹配不可变规则，暂时不读取 application.toml。"""

    rules: tuple[PriceRule, ...]

    def resolve(self, *, provider: str, model: str, at_ms: int) -> PriceRule | None:
        """按 provider、model 和左闭右开的时间范围查唯一规则。

        没有匹配返回 None。重复版本、无效区间、同一模型的重叠窗口、负数或
        非有限单价均为配置错误，抛 ValueError。按调用时刻匹配，不能使用系统当前时间。
        """
        raise NotImplementedError("13.3 查找调用发生时的唯一价格版本")
