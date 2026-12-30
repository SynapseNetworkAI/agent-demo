"""校验、计价并调用业务方提供的写入接口。公共 SDK 不认识工作流或知识库表。"""

from dataclasses import dataclass, replace
from typing import Protocol, TypeVar

from .calculator import CostCalculator
from .models import UsageBatch

Source = TypeVar("Source", contravariant=True)


class UsageAdapter(Protocol[Source]):
    """将一次 SDK 输入及其事件转换为统一数据，原始消息只在适配器内使用。"""

    def extract(self, source: Source, *, invocation_id: str) -> UsageBatch: ...


class UsageWriter(Protocol):
    def save(self, batch: UsageBatch) -> int:
        """按调用号与来源编号幂等合并，返回首次插入的行数，回放和补价不增加行数。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageRecorder:
    """先在事务外校验和计价。全部准备好后仅提交一次，避免持有写锁等待外部服务。"""

    calculator: CostCalculator
    store: UsageWriter

    def record(self, batch: UsageBatch) -> int:
        batch.validate()
        # 数据对象不可变。缺少价格保留 None，后续可重放同一事实补价。
        priced = tuple(replace(item, charge=self.calculator.quote(item)) for item in batch.records)
        return self.store.save(replace(batch, records=priced))
