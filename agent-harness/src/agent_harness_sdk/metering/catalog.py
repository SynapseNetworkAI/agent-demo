"""显式指定价目版本才加载共享价格。保留应用自带价目和不计价两种部署方式。"""

import tomllib
from datetime import date
from decimal import Decimal, InvalidOperation
from importlib.resources import files

from ..timestamps import db_time, unix_ms
from .pricing import PriceRule, VersionedPriceCatalog


def load_catalog(section: dict) -> VersionedPriceCatalog:
    """两个应用读取相同价目版本。未配置规则时保留 Token，不套用测试单价。"""
    if not isinstance(section, dict) or not isinstance(section.get("prices", []), list):
        raise ValueError("metering.prices 必须是 TOML 表数组")

    if "catalog" in section:
        if section != {"catalog": "deepseek-v1"}:
            raise ValueError("请选择支持的价目版本，不能同时指定自定义价格")
        resource = files(__package__).joinpath("deepseek-v1.toml")
        section = tomllib.loads(resource.read_text(encoding="utf-8"), parse_float=Decimal)["metering"]

    def timestamp(value: str) -> int:
        if not isinstance(value, str):
            raise ValueError("价目时间需要东八区整秒文本")
        result = unix_ms(value)
        if db_time(result) != value:
            raise ValueError("价目时间需要东八区整秒文本")
        return result

    # TOML 中不加引号的日期由 tomllib 解析成 date。拒绝字符串和 datetime，
    # 否则类型不一致会让假日悄悄落入工作日高峰价。
    holidays = section.get("off_peak_dates", [])
    if not isinstance(holidays, list) or any(type(day) is not date for day in holidays):
        raise ValueError("metering.off_peak_dates 需要不带引号的 TOML 日期数组")
    rules = []
    for number, spec in enumerate(section.get("prices", []), start=1):
        try:
            rules.append(PriceRule(
                version=spec["version"], provider=spec["provider"], model=spec["model"],
                currency=spec["currency"], valid_from_ms=timestamp(spec["valid_from"]),
                valid_until_ms=timestamp(spec["valid_until"]) if "valid_until" in spec else None,
                input_per_million=Decimal(str(spec["input_per_million"])),
                cache_read_per_million=Decimal(str(spec["cache_read_per_million"])),
                cache_write_per_million=Decimal(str(spec["cache_write_per_million"])),
                output_per_million=Decimal(str(spec["output_per_million"])),
                peak_multiplier=Decimal(str(spec.get("peak_multiplier", 1))),
            ))
        except (OSError, OverflowError, ValueError, TypeError, KeyError, InvalidOperation) as exc:
            raise ValueError(f"metering.prices 第 {number} 条的字段、时间或金额格式错误") from exc
    return VersionedPriceCatalog(rules=tuple(rules), off_peak_dates=frozenset(holidays))
