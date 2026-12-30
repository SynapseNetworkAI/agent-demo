"""自研引擎的可选适配器。上层只需要 AgentClient，无需引用本地会话类和终态枚举。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time

from agent_harness import AgentHarness, FinishReason, HarnessError, HarnessSession

from ..contracts import AgentResult, AgentSession, Invocation, Probe, SessionScope
from ..errors import CallError, Failure, FailureKind, SessionError, SetupError
from ..health import check_model_service
from ..metering.local import LocalTurn, LocalUsageAdapter
from ..telemetry import extract_usage, trace_call


def _now_ms() -> int:
    return int(time() * 1000)


@dataclass(frozen=True, kw_only=True)
class LocalAgentClient:
    profile: str
    harness: AgentHarness
    now_ms: Callable[[], int] = _now_ms

    @property
    def timeout_ms(self) -> int:
        return max(1, int(self.harness.settings.agent.timeout * 1000))

    def initialize(self, *, separate_from: Path | None = None) -> None:
        # 需要跨进程恢复的宿主传入自己的持久化文件，防止误用同一个数据库。
        if separate_from is not None:
            try:
                self.harness.require_persistence(separate_from=separate_from)
            except ValueError as exc:
                raise SetupError("自研 Harness 需要开启 SQLite 自动保存，并与应用使用独立数据库") from exc

    def health_check(self) -> Probe:
        settings = self.harness.settings
        if settings.session.storage == "sqlite" and not settings.session.database.is_file():
            return Probe(False, "自研会话库不存在，请先离线初始化")
        if self.harness.model is not None:
            return Probe(True, "已注入模型，跳过外部模型探测")
        cfg = settings.model
        if cfg.provider == "openai":
            return Probe(False, "自研 OpenAI 适配器的模型调用尚未实现")
        return check_model_service(base_url=cfg.base_url, api_key_env=cfg.api_key_env,
                                   model=cfg.model, timeout=cfg.timeout)

    def validate_input(self, prompt: str) -> None:
        if not prompt.strip():
            raise ValueError("输入不能为空")

    @contextmanager
    def open(self, *, scope: SessionScope, external_session_id: str | None) -> Iterator[AgentSession]:
        try:
            if external_session_id is None:
                session = self.harness.start_session(workspace=scope.workspace)
            else:
                session = self.harness.resume_session(external_session_id, workspace=scope.workspace)
        except (HarnessError, TimeoutError, OSError) as exc:
            raise SessionError(f"自研会话打开失败，原因类型={type(exc).__name__}") from exc
        if not session.id or external_session_id not in (None, session.id):
            raise SessionError("自研 SDK 会话编号与绑定不符")
        yield _Session(self, session)


@dataclass(frozen=True)
class _Session:
    client: LocalAgentClient
    handle: HarnessSession

    @property
    def external_session_id(self) -> str:
        return self.handle.id

    def run(self, call: Invocation, *, prompt: str) -> AgentResult:
        self.client.validate_input(prompt)
        if call.profile != self.client.profile or call.timeout_ms < self.client.timeout_ms:
            raise SetupError("自研模型配置不符或剩余时限不足以启动本地引擎")
        with trace_call(call):
            try:
                result = self.handle.run(prompt)
            except (HarnessError, TimeoutError, OSError) as exc:
                raise CallError.interrupted("自研 Agent", exc) from exc
            if result.session_id != self.external_session_id:
                raise CallError.invalid("自研 SDK 返回的会话编号与当前句柄不符")
            config = self.client.harness.settings.model
            usage = extract_usage(call, lambda: LocalUsageAdapter().extract(
                LocalTurn(provider=config.provider, model=config.model, at_ms=self.client.now_ms(), result=result),
                invocation_id=call.invocation_id,
            ))
            if result.finish_reason is not FinishReason.COMPLETED:
                reason = result.finish_reason.value if isinstance(result.finish_reason, FinishReason) else "unknown"
                kind = FailureKind.TIMEOUT if reason == "timeout" else FailureKind.INTERRUPTED
                raise CallError(Failure(kind, f"自研 Agent 未完成，结束原因={reason}", reason), usage=usage)
            if not result.turn_id or not result.turn_id.strip():
                raise CallError.invalid("自研 SDK 缺少有效的轮次编号", usage=usage)
            if not result.final_response or not result.final_response.strip():
                raise CallError.invalid("自研 Agent 最终回答为空", usage=usage)
            return AgentResult(text=result.final_response, model=config.model, usage=usage,
                               external_session_id=result.session_id, external_turn_id=result.turn_id)
