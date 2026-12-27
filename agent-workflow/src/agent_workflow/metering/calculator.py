"""单条用量的计价边界。只做单位换算和价格匹配，不写库，不查询执行记录。"""

from dataclasses import dataclass

from .models import Charge, ModelUsage
from .pricing import PriceCatalog


@dataclass(frozen=True, slots=True, kw_only=True)
class CostCalculator:
    """13.3 练习。注入目录，保证历史重算可以指定原始价格版本。"""

    catalog: PriceCatalog

    def quote(self, usage: ModelUsage) -> Charge | None:
        """返回本条用量的估算金额。已有 charge 的回执保留原价，不重复查价。

        四种互斥用量分别乘对应的每百万单价。使用 Decimal，在合计后统一转换成
        十亿分之一货币单位，最终按 ROUND_HALF_UP 舍入一次。不要把 total_tokens
        又当作第五项。找不到价格或缺少缓存拆分时返回 None。负用量、布尔值、
        部分缺项或总数不一致应抛 ValueError。价格服务异常保留原始原因向上传播。
        """
        raise NotImplementedError("13.3 计算一次模型调用的分项合计")
