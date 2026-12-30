"""领取前的只读检查。与持有租约后的 LeaseHeartbeat、执行失败后的重试策略分开。"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

from .contracts import AgentExecutor, HealthCheckResult

logger = logging.getLogger(__name__)


@dataclass(kw_only=True)
class HealthMonitor:
    """每个串行 Worker 各自持有。首次遇到候选才检查，不开后台线程，不占用租约。"""

    enabled: bool = True
    interval: int = 60  # 两次真实探测之间至少间隔的秒数。
    clock: Callable[[], float] = monotonic  # 只计算经过时间，不使用可能回拨的系统日期。
    _last: HealthCheckResult | None = field(default=None, init=False)
    _next_check: float = field(default=0, init=False)
    _executor: AgentExecutor | None = field(default=None, init=False, repr=False)

    def ensure_ready(self, executor: AgentExecutor, *, force: bool = False) -> None:
        """检查通过或配置关闭时直接放行。缓存的失败也要抛出，不能被当成空队列。

        探测只返回可公开的诊断。由单步命令或常驻调度器决定如何报告、退出或等待。
        """
        if not self.enabled and not force:
            return
        if force or self._executor is not executor or self._last is None or self.clock() >= self._next_check:
            result = executor.health_check()
            self._executor = executor
            self._last = result
            self._next_check = self.clock() + self.interval
            if result.healthy:
                logger.info("执行器检查通过，%s", result.message)
        self._last.raise_if_unhealthy()
