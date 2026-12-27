"""计量写入用例与协议。计量异常向调用方传播，由 SDK 边界隔离业务结果。"""

from dataclasses import dataclass, replace
from typing import Protocol, TypeVar

from .calculator import CostCalculator
from .models import AttemptUsage, UsageBatch, UsageConflict
from .sqlite_store import SQLiteUsageStore

__all__ = ["UsageAdapter", "UsageStore", "UsageRecorder", "UsageConflict", "SQLiteUsageStore"]
Source = TypeVar("Source", contravariant=True)


class UsageAdapter(Protocol[Source]):
    """将一次 SDK 输入及其事件转换为统一数据，原始消息只在适配器内使用。"""

    def extract(self, source: Source, *, invocation_id: str) -> UsageBatch: ...


class UsageStore(Protocol):
    """以执行日志的 invocation_id 为归属依据，不能凭消息历史猜测任务。"""

    def save(self, batch: UsageBatch) -> int:
        """原子合并本次收到的明细。只返回首次插入行数，补价和重放均不增加行数。"""
        ...

    def load_task(self, run_id: int) -> tuple[AttemptUsage, ...]:
        """包括未采集的尝试。没有尝试时返回空元组，任务不存在抛 KeyError。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRecorder:
    """先在事务外校验和计价。全部准备好后仅提交一次，避免持有写锁等待外部服务。"""

    calculator: CostCalculator
    store: UsageStore

    def record(self, batch: UsageBatch) -> int:
        batch.validate()
        # 数据对象不可变。缺少价格保留 None，后续可重放同一事实补价。
        priced = tuple(replace(item, charge=self.calculator.quote(item)) for item in batch.records)
        return self.store.save(replace(batch, records=priced))
