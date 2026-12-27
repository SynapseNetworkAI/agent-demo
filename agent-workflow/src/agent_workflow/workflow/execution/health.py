"""领取前的只读检查。与持有租约后的 LeaseHeartbeat、执行失败后的重试策略分开。"""

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

import httpx

from ..diagnostics import exception_trace
from .contracts import AgentExecutor, HealthCheckResult

logger = logging.getLogger(__name__)


def public_model_id(value: str) -> str:
    """模型 ID 可以用于排查配置。拒绝把凭据、换行、URL 或整段异常当作编号写入日志。"""
    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,79}", value)
            and "://" not in value and not value.lower().startswith(("sk-", "bearer"))):
        return value
    return "（已隐藏）"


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
    # 只认 id，不能用 name、子串或忽略大小写代替。这里仍在 claim 之前，
    # 配置错误不会拿走租约、递增 epoch 或消耗一次业务尝试。
    if model not in ids:
        examples = "、".join(public_model_id(item) for item in sorted(ids)[:5])
        return HealthCheckResult(False, f"配置的模型 {public_model_id(model)} 不在 /models 中，"
                                 f"请使用精确的模型 ID。可用编号（最多列 5 个）为 {examples}")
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
