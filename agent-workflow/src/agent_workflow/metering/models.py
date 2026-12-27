"""单任务模型费用的数据契约。对象只保存计量事实，不持有 SDK、数据库连接或密钥。"""

import re
from dataclasses import dataclass
from enum import StrEnum

from ..db_time import db_time, unix_ms
from ..workflow.domain.entities import AttemptStatus, Granularity, StepPurpose


def _require_text(name: str, value: object) -> None:
    """拒绝非字符串、空串和纯空白。strip 只用于判断，不改写 SDK 的原始值。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串")


def _non_negative_int(name: str, value: object) -> int:
    """返回校验过的整数。精确检查类型，防止 True 被当成 1、False 被当成 0。"""
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} 必须是非负整数")
    return value


def _event_time_ms(value: str) -> int:
    """只接受能按相同格式往返的东八区日期，避免把带时区、毫秒或仅日期的输入静默改写。"""
    error = "created_at 必须是有效的东八区时间，格式为 YYYY-MM-DD HH:MM:SS"
    if not isinstance(value, str):
        raise ValueError(error)
    try:
        timestamp = unix_ms(value)
        canonical = db_time(timestamp)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError(error) from exc
    if canonical != value:
        raise ValueError(error)
    return timestamp


class UsageConflict(ValueError):
    """同一执行尝试的计量范围或已确认事实冲突，调用方不能覆盖旧凭据。"""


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
class Money:
    """金额采用整数纳单位。1 CNY = 1_000_000_000 纳元，避免小额缓存费用被舍为零。"""

    currency: str     # 三位大写币种代码，例如 CNY。同一报告按币种分别累计。
    cost_amount: int  # 非负整数。未知费用用外层的 None 表达，0 只表示已知零费用。


@dataclass(frozen=True, slots=True, kw_only=True)
class Charge:
    """按当时适用的价目得到的估算值。保存后不随新价目自动变化。"""

    price_version: str  # 不可变版本号，定位到一条具体的计价规则。
    money: Money        # 估算金额与币种，不等同于供应商最终扣款。


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelUsage:
    """一条 SDK 用量事实，对应 workflow_model_calls 的业务字段。

    来源没有缓存拆分时，只允许 TURN 同时留空三个输入字段，保留总量和输出。
    一次模型请求可产生多个工具调用，source_call_id 不能使用工具的 call_id。
    """

    source_call_id: str             # CALL 用稳定会话号和消息号组成，TURN 固定为 @turn。
    provider: str                   # 实际计费路由，例如 deepseek-official。
    model: str                      # 本次请求实际使用的模型，避免把今天的配置套在历史记录上。
    created_at: str                 # 东八区事件时间，例如 2026-12-26 16:43:19。可直接写入 SQLite。
    input_tokens: int | None        # 未缓存输入，已经扣除下列两类缓存。
    cache_read_tokens: int | None   # 缓存命中的输入。
    cache_write_tokens: int | None  # 单独计量的缓存写入。
    output_tokens: int              # 含已计入的推理输出，不重复累加细分项。
    total_tokens: int               # 能拆分时应等于四类互斥用量之和。
    duration_ms: int | None = None  # 时长而非时间点，单位毫秒。不可测时为 None。
    charge: Charge | None = None    # 适配器产出时为空，计价后用新对象携带结果。

    @property
    def created_at_ms(self) -> int:
        """按事件发生时间查价。数据库精确到秒，转换后毫秒尾数固定为 000。"""
        return _event_time_ms(self.created_at)

    def validate(self) -> None:
        """校验单条记录，非法数据抛 ValueError，不修改原对象。

        来源编号、供应商和模型名称去掉空白后都要有内容。数量和可选耗时只接受
        非负整数，注意 Python 中 bool 是 int 的子类。能拆分时核对四项合计。
        只有 @turn 可以同时缺失三类输入，这时总数不得小于输出，也不能附上价格。
        已定价时检查版本非空、三位大写字母币种与非负整数金额。批次粒度另行校验。
        """
        # 1. 时间点用可读日期文本，耗时 duration_ms 仍是毫秒数，两者含义不同。
        _require_text("source_call_id", self.source_call_id)
        _require_text("provider", self.provider)
        _require_text("model", self.model)
        _event_time_ms(self.created_at)
        _non_negative_int("output_tokens", self.output_tokens)
        _non_negative_int("total_tokens", self.total_tokens)
        if self.duration_ms is not None:
            _non_negative_int("duration_ms", self.duration_ms)

        # 2. 部分 SDK 只给整轮总量。此时无法按缓存费率计价，不能用 0 代替未知值。
        if self.input_tokens is None and self.cache_read_tokens is None and self.cache_write_tokens is None:
            if self.source_call_id != "@turn":
                raise ValueError("只有 @turn 整轮记录允许缺少输入明细")
            if self.total_tokens < self.output_tokens:
                raise ValueError("total_tokens 不能小于 output_tokens")
            if self.charge is not None:
                raise ValueError("缺少输入明细的整轮记录不能附带费用")
            return

        # 3. 只要提供任意一项输入，就必须提供全部三项。逐项校验后再求和。
        uncached = _non_negative_int("input_tokens", self.input_tokens)
        read = _non_negative_int("cache_read_tokens", self.cache_read_tokens)
        write = _non_negative_int("cache_write_tokens", self.cache_write_tokens)
        expected = uncached + read + write + self.output_tokens
        if self.total_tokens != expected:
            raise ValueError(f"total_tokens 应为 {expected}，实际为 {self.total_tokens}")

        # 4. 未匹配到价目也能保存用量。只有附带计价结果时才读取 money。
        if self.charge is None:
            return
        if not isinstance(self.charge, Charge) or not isinstance(self.charge.money, Money):
            raise ValueError("charge 必须包含有效的 Money 对象")
        _require_text("price_version", self.charge.price_version)
        money = self.charge.money
        if not isinstance(money.currency, str) or not re.fullmatch(r"[A-Z]{3}", money.currency):
            raise ValueError("currency 必须是三个大写英文字母，例如 CNY")
        _non_negative_int("cost_amount", money.cost_amount)


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageBatch:
    """一次执行尝试收到的计量数据。允许分次到达，最终条数和已收到条数要区分。"""

    invocation_id: str             # ExecutionJournal.begin 的返回值。接管复用，真实重试换新。
    granularity: Granularity       # 首次确定后不能切换，避免明细与汇总重复收费。
    expected_count: int | None     # 已确认的应有条数。未知填 None，确认未发出请求才可填 0。
    records: tuple[ModelUsage, ...]  # 这次收到的记录，可以只是已有批次的一部分。

    def validate(self) -> None:
        """UsageBatch 仅在内存中传递。此处核对单次上报，仓储另检查累计条数。"""
        _require_text("invocation_id", self.invocation_id)
        if not isinstance(self.granularity, Granularity):
            raise ValueError("无效的计量粒度")
        if self.expected_count is not None:
            _non_negative_int("expected_count", self.expected_count)
            if len(self.records) > self.expected_count:
                raise UsageConflict("本次用量行数超过应有条数")
            if self.granularity is Granularity.TURN and self.expected_count > 1:
                raise UsageConflict("整轮用量最多一条")
        seen = set()
        for item in self.records:
            item.validate()
            if (item.source_call_id == "@turn") != (self.granularity is Granularity.TURN):
                raise UsageConflict("来源编号与计量粒度不符")
            if item.source_call_id in seen:
                raise UsageConflict("同一批次包含重复响应编号")
            seen.add(item.source_call_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptUsage:
    """从执行日志出发读回的一次尝试。无计量行的旧尝试也必须出现在报告分母里。"""

    step_id: str                  # 所属逻辑步骤，例如 execute-3。
    purpose: StepPurpose | None   # 开发、写测试或修复，缺失用途不擅自归类。
    invocation_id: str            # 本次用量与执行凭据的关联键。
    attempt_no: int               # 步骤内从 1 开始的真实尝试序号，区别于租约 epoch。
    status: AttemptStatus         # 即使 FAILED 或 UNKNOWN 也可能已产生费用。
    batch: UsageBatch | None      # 未采集为 None，已知零消耗为 expected_count=0 的空批次。
