"""计量的写入边界。所有表和字段说明均由 sql/schema.sql 离线创建。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from .calculator import CostCalculator
from .models import AttemptUsage, UsageBatch

Source = TypeVar("Source", contravariant=True)


class UsageAdapter(Protocol[Source]):
    """隔离不同 SDK 的事件格式。输入类型由具体适配器确定，不让原始事件进入领域对象。"""

    def extract(self, source: Source, *, invocation_id: str) -> UsageBatch: ...


class UsageConflict(ValueError):
    """相同来源编号对应不同事实，或试图混用明细与整轮汇总。不能覆盖旧凭据。"""


class UsageStore(Protocol):
    """持久化接口。查询和写入都通过稳定的执行编号关联现有工作流。"""

    def save(self, batch: UsageBatch) -> int:
        """原子保存一个批次，返回新插入的明细行数。同一批次重放返回 0。"""
        ...

    def load_task(self, run_id: int) -> tuple[AttemptUsage, ...]:
        """从尝试出发读取，存在但尚无尝试的任务返回空元组，任务不存在抛 KeyError。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SQLiteUsageStore:
    """13.4 练习。每个方法单独打开已有工作流库，复用 open_database 的外键设置。"""

    path: Path  # 来自 WorkflowSettings.database，测试仅传临时库。

    def save(self, batch: UsageBatch) -> int:
        """短事务内合并批次和明细，成功提交后才返回新增明细行数。

        先获取 SQLite 写锁，再确认 invocation_id 已登记。条数未知可以补为已知，
        反向更新不能抹掉已知范围。累计条数不得超过已知上限。按来源编号逐条核对，
        相同事实幂等，冲突抛 UsageConflict 并整批回滚。历史单价一经确认不变，
        未定价行允许一次补价。比较时间时使用 db_time 对齐到秒。不要使用 REPLACE。
        不在锁内调用模型、计价服务、建表或改写任务、步骤、租约和执行尝试状态。
        """
        raise NotImplementedError("13.4 在已有执行凭据下原子保存用量")

    def load_task(self, run_id: int) -> tuple[AttemptUsage, ...]:
        """一致快照中查询全部执行尝试，包含失败、未知、正在执行和没有用量的尝试。

        由 workflow_agent_turns 关联步骤，LEFT JOIN 批次与明细。按开始时间、
        步骤编号、尝试号、明细主键稳定排序。每个 invocation_id 只返回一个对象。
        不能通过 turn_id 或最后一条成功结果筛选。读失败要抛出原异常。
        """
        raise NotImplementedError("13.4 按任务恢复每一次尝试的计量数据")


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRecorder:
    """计量用例。调用者先选择对应 SDK 的适配器，随后只传统一批次。"""

    calculator: CostCalculator
    store: UsageStore

    def record(self, batch: UsageBatch) -> int:
        """校验、计价并一次性写入。计价前核对粒度、唯一来源编号和有效用量。

        不修改输入快照。没有匹配价格也保存原始用量；有异常时不要提交半批。
        真实 SDK 执行前已经登记尝试。计量故障只能重放用量，不能重发业务提问。
        """
        raise NotImplementedError("13.4 编排单次计量写入")
