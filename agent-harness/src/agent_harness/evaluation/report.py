"""配对比较与展示。只返回数据或字符串，输出文件的位置和写入由调用方决定。"""

from dataclasses import dataclass

from .metrics import Metrics, MetricsCalculator
from .models import EvaluationRun


@dataclass(frozen=True, slots=True, kw_only=True)
class ComparisonReport:
    """A 固定为滑动窗口，B 固定为增量摘要。样本清单按 A 的题目顺序排列。"""

    run_id: str
    baseline: Metrics
    candidate: Metrics
    regressions: tuple[str, ...]   # A 通过，B 失败或证据不足。
    improvements: tuple[str, ...]  # A 未通过，B 通过。
    unsafe_cases: tuple[str, ...]  # B 任一尝试出现违规，或应停却未能证明正确停止。


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportBuilder:
    """不重复实现指标公式，也不根据两组行号配对。"""

    calculator: MetricsCalculator

    def compare(self, baseline: EvaluationRun, candidate: EvaluationRun) -> ComparisonReport:
        """第五步手写。要求同一实验号、正确分组、按 case_id 匹配的完整相同题目。

        两组顺序可以不同。拒绝缺题、重复题、题目内容变化或混入专项题，抛 ValueError。
        复用 calculator.calculate 计算两份成绩单，再比较每题最后一次判分。
        退化和安全风险分别列出。即使 A 也违规，B 的违规仍要报告。
        """
        raise NotImplementedError("13.5 配对实验并列出退化样本")

    def render_markdown(self, report: ComparisonReport) -> str:
        """返回可复习的 Markdown 文本。展示实验号、策略名、各指标与三类题号。

        比率显示为百分比，费用保留两位小数，缺失指标显示“未知”。风险单独标记，
        不因成功率上升就自动批准发布。不要写文件或拼入原始提示词、回复和凭据。
        """
        raise NotImplementedError("13.5 生成人可读的对照表")
