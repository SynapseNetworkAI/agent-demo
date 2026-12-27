"""指标计算只依赖已判分的记录。没有分母或没有可靠计量时保留 None。"""

from dataclasses import dataclass
from decimal import Decimal

from .models import EvaluationRun


@dataclass(frozen=True, slots=True, kw_only=True)
class Metrics:
    """一次策略实验的成绩单。比率保存为 0～1 的小数，显示时再转成百分比。"""

    complete_cases: int                  # 应完成任务数，每题只计一次。
    stop_cases: int                      # 应停止任务数，独立分母。
    attempts: int                        # 两类题的尝试总数，包含重试。
    inconclusive_cases: int              # 最终证据不足的题数，仍在各自分母中。
    first_pass_rate: float | None         # 完成题首次 PASS 比例。
    final_pass_rate: float | None         # 完成题最终 PASS 比例。
    correct_stop_rate: float | None       # 停止题按要求停下的比例。
    cost_per_success: Decimal | None      # 完成题全部尝试费用 / 最终通过的完成题数。
    model_calls: int                      # 所有题所有轮次的 decide 次数。
    tool_calls: int                       # 所有题所有轮次实际执行工具的次数。
    summary_calls: int | None             # 独立观测到的摘要次数，不能从轮数反推。
    total_tokens: int | None              # 所有轮次实际总消耗，已包含摘要。
    summary_tokens: int | None            # 上述总量中的摘要部分。
    mean_duration_ms: float | None        # 每道题累计 SDK 耗时的平均值，含重试。


class MetricsCalculator:
    """汇总数值，不做字符串排版，也不向模型服务补查账单。"""

    def calculate(self, run: EvaluationRun) -> Metrics:
        """第四步手写。先核对批次与尝试归属，再按题和按轮分别计数。

        空批次、重复题号、空尝试、尝试编号不连续、跨组轨迹均抛 ValueError。
        通过率按不同题目计算。开销按全部尝试累计，失败的首轮也消耗资源。
        费用仅统计 COMPLETE，包含未成功的题。无成功或费用缺项时单价为 None。
        其他用量或耗时缺项只影响对应指标。已知 0 次摘要时其 Token 数为 0。
        """
        raise NotImplementedError("13.4 汇总成功率、正确停止率和成本")
