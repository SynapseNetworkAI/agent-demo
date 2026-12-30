"""公共模型服务就绪探测。缓存周期与 Worker 领取策略由应用自行负责。"""

import os
import re

import httpx

from .contracts import Probe
from .diagnostics import exception_trace


def public_model_id(value: str) -> str:
    """模型 ID 可以用于排查配置。拒绝把凭据、换行、URL 或整段异常当作编号写入日志。"""
    if (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,79}", value)
            and "://" not in value and not value.lower().startswith(("sk-", "bearer"))):
        return value
    return "（已隐藏）"


def check_model_service(*, base_url: str, api_key_env: str, model: str,
                        timeout: float) -> Probe:
    """探测兼容的模型列表端点，不发推理请求，也不往业务会话写测试消息。

    使用执行器实际配置的端点、凭据变量与模型名。服务错误仅保留类别，
    不回显响应正文或异常文本。拒绝跳转，避免将凭据转发给另一个服务。
    """
    key = os.environ.get(api_key_env, "").strip()
    if not key:
        return Probe(False, f"未配置模型服务密钥，请设置 {api_key_env}")
    try:
        # 探测使用短超时，不能按 Agent 的整个任务时限阻塞队列。
        response = httpx.get(
            base_url.rstrip("/") + "/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=min(timeout, 5.0), follow_redirects=False,
        )
        if response.status_code in (401, 403):
            return Probe(False, f"模型服务认证或授权失败，HTTP {response.status_code}，请检查凭据")
        if response.status_code == 429:
            return Probe(False, "模型服务限流，HTTP 429", retryable=True)
        if response.status_code != 200:
            return Probe(False, f"模型列表请求失败，HTTP {response.status_code}",
                                     retryable=response.status_code in (408, 500, 502, 503, 504))
    except httpx.TimeoutException as exc:
        return Probe(False, "模型列表请求超时", retryable=True, probe_trace=exception_trace(exc))
    except httpx.NetworkError as exc:
        return Probe(False, f"模型服务网络异常，{type(exc).__name__}", retryable=True,
                                 probe_trace=exception_trace(exc))
    except (httpx.InvalidURL, httpx.UnsupportedProtocol, ValueError) as exc:
        return Probe(False, "模型服务地址或请求配置无效", probe_trace=exception_trace(exc))
    except httpx.HTTPError as exc:
        return Probe(False, f"模型列表请求失败，{type(exc).__name__}", probe_trace=exception_trace(exc))

    try:
        payload = response.json()
    except ValueError as exc:
        return Probe(False, "模型列表响应不是有效的 JSON", probe_trace=exception_trace(exc))

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return Probe(False, "模型列表缺少 data 数组")
    ids = {item["id"] for item in items if isinstance(item, dict)
           and isinstance(item.get("id"), str) and item["id"].strip()}
    if not ids:
        return Probe(False, "模型列表没有可用的模型编号")
    # 只认 id，不能用 name、子串或忽略大小写代替。这里仍在 claim 之前，
    # 配置错误不会拿走租约、递增 epoch 或消耗一次业务尝试。
    if model not in ids:
        examples = "、".join(public_model_id(item) for item in sorted(ids)[:5])
        return Probe(False, f"配置的模型 {public_model_id(model)} 不在 /models 中，"
                                 f"请使用精确的模型 ID。可用编号（最多列 5 个）为 {examples}")
    return Probe(True, "模型列表可访问，已找到配置的模型")
