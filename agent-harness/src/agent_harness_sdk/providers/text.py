"""OpenAI 兼容的无工具文本生成。每次只 POST 一次，不启动 Agent 子进程或加载工程。"""

import os
from dataclasses import dataclass
from time import time
from urllib.parse import urlsplit

import httpx

from ..contracts import Completion, Invocation, Probe
from ..errors import CallError, Failure, FailureKind, SetupError
from ..health import check_model_service
from ..metering import Granularity, ModelUsage, UsageBatch
from ..telemetry import extract_usage, trace_call
from ..timestamps import db_time


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatSettings:
    profile: str
    provider: str             # 价格路由，须与应用价目中的名称一致。
    base_url: str             # 服务根地址，如 https://api.deepseek.com。
    model: str
    api_key_env: str          # 只收环境变量名。客户端在调用时读取密钥。
    max_tokens: int

    def __post_init__(self) -> None:
        if not all(isinstance(x, str) and x.strip() for x in
                   (self.profile, self.provider, self.base_url, self.model, self.api_key_env)):
            raise SetupError("文本服务配置不完整")
        url = urlsplit(self.base_url)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or not (url.scheme == "https" or (local and url.scheme == "http"))):
            raise SetupError("文本服务需使用不含凭据的 HTTPS 地址，本机调试允许 HTTP")
        if type(self.max_tokens) is not int or self.max_tokens <= 0:
            raise SetupError("max_tokens 必须为正整数")


@dataclass(frozen=True)
class ChatModel:
    config: ChatSettings
    transport: httpx.BaseTransport | None = None  # 用于离线契约测试，生产使用默认传输。

    def health_check(self) -> Probe:
        return check_model_service(base_url=self.config.base_url, api_key_env=self.config.api_key_env,
                                   model=self.config.model, timeout=5)

    def _usage(self, call: Invocation, body: dict, model: str) -> UsageBatch:
        """响应中的输入总数包含缓存命中。缺少分类时保留总量，禁止将其全部当成未命中。"""
        counts = body["usage"]
        total_in = counts["prompt_tokens"]
        hit = counts.get("prompt_cache_hit_tokens")
        if hit is None:
            hit = (counts.get("prompt_tokens_details") or {}).get("cached_tokens")
        miss = counts.get("prompt_cache_miss_tokens")
        if type(total_in) is not int or total_in < 0:
            raise ValueError("输入总量无效")
        if miss is not None and hit is None:
            hit = total_in - miss
        if hit is not None and miss is None:
            miss = total_in - hit
        if hit is not None and hit + miss != total_in:
            raise ValueError("缓存拆分和输入总量不符")
        output = counts["completion_tokens"]
        total = counts["total_tokens"]
        if total_in + output != total:
            raise ValueError("模型返回的 Token 总量不符")
        # 缺少稳定响应号或缓存拆分时，单次 POST 可以降为整轮口径，不能编造逐次凭据。
        per_call = bool(body.get("id")) and hit is not None
        created = body.get("created")
        item = ModelUsage(
            source_call_id=body["id"] if per_call else "@turn",
            provider=self.config.provider, model=model,
            created_at=db_time(created * 1000 if type(created) is int else int(time() * 1000)),
            input_tokens=miss, cache_read_tokens=hit, cache_write_tokens=0 if hit is not None else None,
            output_tokens=output, total_tokens=total,
        )
        return UsageBatch(invocation_id=call.invocation_id, records=(item,), expected_count=1,
                          granularity=Granularity.CALL if per_call else Granularity.TURN)

    def generate(self, call: Invocation, *, instruction: str, content: str) -> Completion:
        """仅传系统指令和用户数据。错误、截断、工具请求或空正文均不能作为最终答案。"""
        if call.profile != self.config.profile or call.timeout_ms <= 0:
            raise SetupError("调用配置与文本模型不匹配或请求超时参数无效")
        key = os.getenv(self.config.api_key_env, "").strip()
        if not key:
            raise SetupError(f"未设置环境变量 {self.config.api_key_env}")
        payload = {
            "model": self.config.model, "max_tokens": self.config.max_tokens, "stream": False,
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": content}],
        }
        with trace_call(call):
            try:
                with httpx.Client(transport=self.transport, timeout=call.timeout_ms / 1000,
                                  follow_redirects=False) as client:
                    response = client.post(self.config.base_url.rstrip("/") + "/chat/completions",
                                           headers={"Authorization": f"Bearer {key}"}, json=payload)
            except httpx.TimeoutException as exc:
                raise CallError(Failure(FailureKind.TIMEOUT, "文本请求超时")) from exc
            except httpx.HTTPError as exc:
                raise CallError(Failure(FailureKind.DISCONNECTED, "文本服务连接失败")) from exc
            if response.status_code != 200:
                kind = (FailureKind.REJECTED if response.status_code in (400, 401, 403)
                        else FailureKind.INTERRUPTED)
                raise CallError(Failure(kind, f"文本服务返回 HTTP {response.status_code}"))
            try:
                body = response.json()
            except ValueError as exc:
                raise CallError.invalid("文本服务未返回有效 JSON") from exc
            if not isinstance(body, dict):
                raise CallError.invalid("文本服务回执结构异常")
            model = body.get("model") or self.config.model
            usage = (extract_usage(call, lambda: self._usage(call, body, model))
                     if body.get("usage") is not None else None)
            choices = body.get("choices")
            choice = choices[0] if isinstance(choices, list) and choices else None
            message = choice.get("message") if isinstance(choice, dict) else None
            text = message.get("content") if isinstance(message, dict) else None
            if (not isinstance(text, str) or not text.strip() or choice.get("finish_reason") != "stop"
                    or message.get("tool_calls") or message.get("function_call") or message.get("server_tool_calls")
                    or not isinstance(model, str)):
                raise CallError.invalid("文本生成未正常完成或回执包含工具请求", usage=usage)
            return Completion(text=text, model=model, usage=usage)
