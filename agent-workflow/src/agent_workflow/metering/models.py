"""工作流的任务维度与报告口径。按任务关联公共 SDK 的用量回执。"""

from dataclasses import dataclass
from enum import StrEnum

from agent_harness_sdk.metering import UsageBatch

from ..workflow.domain.entities import AttemptStatus, StepPurpose


class UsageStatus(StrEnum):
    """采集完整度的分母是已登记的执行尝试，与是否查到单价无关。"""

    COMPLETE = "COMPLETE"  # 每次尝试的应有条数均已确认且收到相应明细，含已确认零消耗。
    PARTIAL = "PARTIAL"    # 收到部分明细，或某些尝试的范围未知。
    UNKNOWN = "UNKNOWN"    # 没有可核实的用量证据。


class PricingStatus(StrEnum):
    """只评价已经收到的记录。已知记录全部定价也不能证明用量采集完整。"""

    PRICED = "PRICED"
    PARTIAL = "PARTIAL"
    UNPRICED = "UNPRICED"
    UNKNOWN = "UNKNOWN"  # 无记录时没有计价分母，包括确认零请求的情况。


class Coverage(StrEnum):
    """任务模型费用的完整性，和工作流是否成功交付互相独立。"""

    COMPLETE = "COMPLETE"  # 所有尝试均已核实范围并计价，包括已证实零消耗的尝试。
    PARTIAL = "PARTIAL"    # 只掌握部分用量或金额，不能把已知小计当作全额。
    UNKNOWN = "UNKNOWN"    # 没有可用计量证据。空任务和缺失归档均不能显示成免费。


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptUsage:
    """从执行日志出发读回的一次尝试。无计量行的旧尝试也必须出现在报告分母里。"""

    step_id: str                  # 所属逻辑步骤，例如 execute-3。
    purpose: StepPurpose | None   # 开发、写测试或修复，缺失用途不擅自归类。
    invocation_id: str            # 本次用量与执行凭据的关联键。
    attempt_no: int               # 步骤内从 1 开始的真实尝试序号，区别于租约 epoch。
    status: AttemptStatus         # 即使 FAILED 或 UNKNOWN 也可能已产生费用。
    batch: UsageBatch | None      # 未采集为 None，已知零消耗为 expected_count=0 的空批次。
