"""公共诊断记录只包含可枚举的阶段、内部标识和计数，原文与密钥不进入日志。"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from time import monotonic
from typing import Protocol

from .contracts import Completion, Invocation, TextModel
from .diagnostics import exception_trace
from .errors import CallError, FailureKind
from .metering import UsageBatch


class Phase(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"  # 例如发送后断连，无法证明模型是否完成。


@dataclass(frozen=True, slots=True)
class CallEvent:
    call: Invocation
    phase: Phase
    elapsed_ms: int
    error_type: str | None = None  # 只给异常类名，不传异常正文、请求、文件名和响应。


class UsageSink(Protocol):
    def record(self, batch: UsageBatch) -> int:
        """上报部分或最终用量。接收端按调用号与模型响应号去重，冲突时告警。"""
        ...


def log_event(logger: logging.Logger, event: CallEvent) -> None:
    """诊断元数据使用应用生成的标识。异常堆栈由应用在受控出口记录一次。"""
    level = logging.WARNING if event.phase in (Phase.FAILED, Phase.UNKNOWN) else logging.INFO
    logger.log(level, "harness trace=%s invocation=%s profile=%s phase=%s elapsed_ms=%s error=%s",
               event.call.trace_id, event.call.invocation_id, event.call.profile,
               event.phase.value, event.elapsed_ms, event.error_type or "-")


def observe_usage(recorder: UsageSink, invocation_id: str, extract: Callable[[], UsageBatch],
                  *, logger: logging.Logger) -> None:
    """计量失败只允许补录原凭据，不覆盖业务结论，更不能触发 Agent 重发。"""
    try:
        # 把解析和落库都放进同一个异常边界。回执归属错了就拒绝整批，防止重试时把费用记到另一次尝试。
        batch = extract()
        if batch.invocation_id != invocation_id:
            raise ValueError("回执与执行尝试不匹配")
        recorder.record(batch)
    except Exception as exc:
        logger.error("用量采集失败，保留业务结果 | invocation_id=%s\n%s", invocation_id, exception_trace(exc))


def extract_usage(call: Invocation, extract: Callable[[], UsageBatch]) -> UsageBatch | None:
    """计量解析与执行结论隔离。缺少用量时保留未知，禁止通过重发修复统计。"""
    try:
        batch = extract()
        if batch.invocation_id != call.invocation_id:
            raise ValueError("用量归属不符")
        batch.validate()
        return batch
    except Exception as exc:
        logging.getLogger(__name__).error("用量解析失败 | invocation_id=%s\n%s",
                                         call.invocation_id, exception_trace(exc))
        return None


@contextmanager
def trace_call(call: Invocation) -> Iterator[None]:
    """每次真实请求记录开始与一个终态，异常继续向上层传播。"""
    logger = logging.getLogger(__name__)
    start = monotonic()
    log_event(logger, CallEvent(call, Phase.STARTED, 0))
    try:
        yield
    except Exception as exc:
        phase = Phase.FAILED
        if isinstance(exc, CallError) and exc.failure.kind is not FailureKind.REJECTED:
            phase = Phase.UNKNOWN
        log_event(logger, CallEvent(call, phase, int((monotonic() - start) * 1000), type(exc).__name__))
        raise
    else:
        log_event(logger, CallEvent(call, Phase.SUCCEEDED, int((monotonic() - start) * 1000)))


def generate_metered(model: TextModel, call: Invocation, *, instruction: str, content: str,
                     usage: UsageSink) -> Completion:
    """单次生成的统一出口。截断等异常可以带用量，记账失败禁止覆盖问答结果或触发重发。"""
    batch = None
    try:
        result = model.generate(call, instruction=instruction, content=content)
        batch = result.usage
        return result
    except CallError as exc:
        batch = exc.usage
        raise
    finally:
        if batch is not None:
            observe_usage(usage, call.invocation_id, lambda: batch, logger=logging.getLogger(__name__))
