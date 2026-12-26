"""领取前的只读检查。与持有租约后的 LeaseHeartbeat、执行失败后的重试策略分开。"""

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

import httpx

from .diagnostics import exception_trace
from .runner import AgentExecutor, HealthCheckResult

logger = logging.getLogger(__name__)


def check_model_service(*, base_url: str, api_key_env: str, model: str,
                        timeout: float) -> HealthCheckResult:
    """探测兼容的模型列表端点，不发推理请求，也不往业务会话写测试消息。

    使用执行器实际配置的端点、凭据变量与模型名。服务错误仅保留类别，
    不回显响应正文或异常文本。拒绝跳转，避免将凭据转发给另一个服务。
    """
    key = os.environ.get(api_key_env, "").strip()
    if not key:
        return HealthCheckResult(False, f"未配置模型服务密钥，请设置 {api_key_env}")
    try:
        # 探测使用短超时，不能按 Agent 的整个任务时限阻塞队列。
        response = httpx.get(
            base_url.rstrip("/") + "/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=min(timeout, 5.0), follow_redirects=False,
        )
        if response.status_code in (401, 403):
            return HealthCheckResult(False, f"模型服务认证或授权失败，HTTP {response.status_code}，请检查凭据")
        if response.status_code == 429:
            return HealthCheckResult(False, "模型服务限流，HTTP 429", retryable=True)
        if response.status_code != 200:
            return HealthCheckResult(False, f"模型列表请求失败，HTTP {response.status_code}",
                                     retryable=response.status_code in (408, 500, 502, 503, 504))
    except httpx.TimeoutException as exc:
        return HealthCheckResult(False, "模型列表请求超时", retryable=True, probe_trace=exception_trace(exc))
    except httpx.NetworkError as exc:
        return HealthCheckResult(False, f"模型服务网络异常，{type(exc).__name__}", retryable=True,
                                 probe_trace=exception_trace(exc))
    except (httpx.InvalidURL, httpx.UnsupportedProtocol, ValueError) as exc:
        return HealthCheckResult(False, "模型服务地址或请求配置无效", probe_trace=exception_trace(exc))
    except httpx.HTTPError as exc:
        return HealthCheckResult(False, f"模型列表请求失败，{type(exc).__name__}", probe_trace=exception_trace(exc))

    try:
        payload = response.json()
    except ValueError as exc:
        return HealthCheckResult(False, "模型列表响应不是有效的 JSON", probe_trace=exception_trace(exc))

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return HealthCheckResult(False, "模型列表缺少 data 数组")
    ids = {item["id"] for item in items if isinstance(item, dict)
           and isinstance(item.get("id"), str) and item["id"].strip()}
    if not ids:
        return HealthCheckResult(False, "模型列表没有可用的模型编号")
    # 网关可能只列出别名，运行时使用带版本的模型名。连通性通过不保证指定模型能推理。
    if model not in ids:
        return HealthCheckResult(True, "模型列表可访问，未列出配置的精确模型名，请核对别名")
    return HealthCheckResult(True, "模型列表可访问，已找到配置的模型")


@dataclass(kw_only=True)
class HealthMonitor:
    """每个串行 Worker 各自持有。首次遇到候选才检查，不开后台线程，不占用租约。"""

    enabled: bool = True
    interval: int = 60  # 两次真实探测之间至少间隔的秒数。
    clock: Callable[[], float] = monotonic  # 只计算经过时间，不使用可能回拨的系统日期。
    _last: HealthCheckResult | None = field(default=None, init=False)
    _next_check: float = field(default=0, init=False)
    _executor: AgentExecutor | None = field(default=None, init=False, repr=False)

    def ensure_ready(self, executor: AgentExecutor) -> None:
        """检查通过或配置关闭时直接放行。缓存的失败也要抛出，不能被当成空队列。

        探测只返回可公开的诊断。由单步命令或常驻调度器决定如何报告、退出或等待。
        """
        if not self.enabled:
            return
        if self._executor is not executor or self._last is None or self.clock() >= self._next_check:
            result = executor.health_check()
            self._executor = executor
            self._last = result
            self._next_check = self.clock() + self.interval
            if result.healthy:
                logger.info("执行器检查通过，%s", result.message)
        self._last.raise_if_unhealthy()
