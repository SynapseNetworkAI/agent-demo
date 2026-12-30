"""一次 session.run 的用量范围，包含工具往返和触发摘要的模型调用。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .result import TokenUsage


# 按调用隔离，避免并发请求共用模型实例时混入其他任务的用量。
_samples: ContextVar[list[TokenUsage | None] | None] = ContextVar("usage_samples", default=None)


@contextmanager
def collect_usage() -> Iterator[list[TokenUsage | None]]:
    samples: list[TokenUsage | None] = []
    token = _samples.set(samples)
    try:
        yield samples
    finally:
        _samples.reset(token)


def record_usage(usage: TokenUsage | None) -> None:
    samples = _samples.get()
    if samples is not None:
        samples.append(usage)


def total_usage(samples: list[TokenUsage | None]) -> TokenUsage | None:
    # 一次响应缺少用量时不把剩余请求的部分数据当成完整消耗。
    if not samples or None in samples:
        return None
    return TokenUsage(
        input_tokens=sum(s.input_tokens for s in samples if s is not None),
        output_tokens=sum(s.output_tokens for s in samples if s is not None),
        total_tokens=sum(s.total_tokens for s in samples if s is not None),
    )
