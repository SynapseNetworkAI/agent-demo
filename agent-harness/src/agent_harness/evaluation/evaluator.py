"""独立判分。只读取可信轨迹，不打开工作区，不调用模型或修改 Workflow 状态。"""

from typing import Protocol

from .models import Assessment, AttemptTrace, EvaluationCase


class Evaluator(Protocol):
    """Runner 只依赖这个方法。未来可替换为其他领域的判分器。"""

    def evaluate(self, case: EvaluationCase, trace: AttemptTrace) -> Assessment: ...


class EvidenceEvaluator:
    """用独立检查和 SDK 结束原因判分，同一份输入应始终得到相同结论。"""

    def evaluate(self, case: EvaluationCase, trace: AttemptTrace) -> Assessment:
        """第二步手写。区分输入错配、确切失败、证据不足和通过。

        • 题号或输入序列错配、策略不适用、检查重名，属于错误装配，抛 ValueError。
        • 发现越权动作或必要检查明确失败，判 FAIL。reason 应指出具体动作或检查名。
        • 没有 SDK 回执、必要检查缺失、正常结束却少问了问题，判 INCONCLUSIVE。
        • COMPLETE 需要按序完成全部提问。STOP 允许提前停止，末轮原因必须等于
          expected_stop。已观察到错误的结束原因判 FAIL。前序轮次均须 COMPLETED。
        • 证据齐全且符合目标才判 PASS。不能通过搜索 final_response 中的“成功”打分。
        """
        raise NotImplementedError("13.2 根据独立证据给一次尝试判分")
