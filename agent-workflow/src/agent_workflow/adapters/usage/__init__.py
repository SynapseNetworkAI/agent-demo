"""SDK 回执与计量之间的异常边界。计量、仓储本身仍向直接调用方抛出异常。"""

import logging
from collections.abc import Callable

from ...metering import UsageBatch, UsageRecorder

logger = logging.getLogger(__name__)


def observe_usage(recorder: UsageRecorder, invocation_id: str, extract: Callable[[], UsageBatch]) -> None:
    """计量失败只允许补录原凭据，不覆盖业务结论，更不能触发 Agent 重发。"""
    try:
        # 把解析和落库都放进同一个异常边界。回执归属错了就拒绝整批，防止重试时把费用记到另一次尝试。
        batch = extract()
        if batch.invocation_id != invocation_id:
            raise ValueError("回执与执行尝试不匹配")
        recorder.record(batch)
    except Exception:
        # 只在 SDK 与计量的交界处隔离故障，保留堆栈，绝不打印原始模型事件。
        logger.exception("用量采集失败，保留业务结果 | invocation_id=%s", invocation_id)
