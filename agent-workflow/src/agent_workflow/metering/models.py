"""单任务模型费用的数据契约。对象只保存计量事实，不持有 SDK、数据库连接或密钥。"""

from dataclasses import dataclass
from enum import StrEnum

from ..workflow.domain.entities import AttemptStatus, StepPurpose


class Granularity(StrEnum):
    """执行一次 session.run 可以产生多次模型请求，也可能只拿到一条合计。"""

    CALL = "CALL"  # 每个独立模型响应一条。工具调用次数不等于模型调用次数。
    TURN = "TURN"  # 整个 SDK 输入最多一条。不能再把同一输入的逐次明细加进来。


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
    created_at: int                 # 用量事件时间，Unix 毫秒。SQLite 使用 db_time 转为东八区文本。
    input_tokens: int | None        # 未缓存输入，已经扣除下列两类缓存。
    cache_read_tokens: int | None   # 缓存命中的输入。
    cache_write_tokens: int | None  # 单独计量的缓存写入。
    output_tokens: int              # 含已计入的推理输出，不重复累加细分项。
    total_tokens: int               # 能拆分时应等于四类互斥用量之和。
    duration_ms: int | None = None  # 时长而非时间点，单位毫秒。不可测时为 None。
    charge: Charge | None = None    # 适配器产出时为空，计价后用新对象携带结果。

    def validate(self) -> None:
        """13.1 练习。校验单条记录，非法数据抛 ValueError，不修改原对象。

        来源编号、供应商和模型名称去掉空白后都要有内容。数量和可选耗时只接受
        非负整数，注意 Python 中 bool 是 int 的子类。能拆分时核对四项合计。
        只有 @turn 可以同时缺失三类输入，这时总数不得小于输出，也不能附上价格。
        已定价时检查版本非空、三位大写字母币种与非负整数金额。批次粒度另行校验。
        """
        raise NotImplementedError("13.1 校验一条用量记录")


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageBatch:
    """一次执行尝试收到的计量数据。允许分次到达，最终条数和已收到条数要区分。"""

    invocation_id: str             # ExecutionJournal.begin 的返回值。接管复用，真实重试换新。
    granularity: Granularity       # 首次确定后不能切换，避免明细与汇总重复收费。
    expected_count: int | None     # 已确认的应有条数。未知填 None，确认未发出请求才可填 0。
    records: tuple[ModelUsage, ...]  # 这次收到的记录，可以只是已有批次的一部分。


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptUsage:
    """从执行日志出发读回的一次尝试。无计量行的旧尝试也必须出现在报告分母里。"""

    step_id: str                  # 所属逻辑步骤，例如 execute-3。
    purpose: StepPurpose | None   # 开发、写测试或修复，缺失用途不擅自归类。
    invocation_id: str            # 计量批次与执行凭据的关联键。
    attempt_no: int               # 步骤内从 1 开始的真实尝试序号，区别于租约 epoch。
    status: AttemptStatus         # 即使 FAILED 或 UNKNOWN 也可能已产生费用。
    batch: UsageBatch | None      # 未采集为 None，已知零消耗为 expected_count=0 的空批次。
