"""可选的官方 Codex Python SDK 适配器。每次打开一个运行时，在线程 ID 与业务会话间显式绑定。"""

import asyncio
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time
from uuid import UUID

from openai_codex import ApprovalMode, AsyncCodex, AsyncThread, CodexConfig, CodexError, Sandbox, TurnResult

from ..archive import TurnMessage
from ..contracts import AgentResult, AgentSession, Invocation, PermissionMode, Probe, SessionScope
from ..diagnostics import exception_trace
from ..errors import CallError, Failure, FailureKind, SessionError, SetupError
from ..metering import Granularity, ModelUsage, UsageBatch
from ..telemetry import extract_usage, trace_call
from ..timestamps import db_time

_RUNTIME_ERRORS = (CodexError, OSError, RuntimeError, ValueError, TimeoutError)


def _config(home: Path, cwd: Path) -> CodexConfig:
    """独立 CODEX_HOME，凭据由运维单独配置。禁止通过工作目录继承发布令牌和 SSH 代理。"""
    # 官方客户端先复制父进程环境，再叠加 env。仅传入允许的几项不会移除已有密钥。
    # 清空未列入运行所需集合的变量，使用专用登录态，避免复用宿主的 Git 或模型凭据。
    allow = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT",
             "USER", "LOGNAME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE"}
    env = {name: "" for name in os.environ if name not in allow}
    env.update(HOME=str(home), CODEX_HOME=str(home), GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="", GIT_SSH_COMMAND="false", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CEILING_DIRECTORIES=str(cwd.parent))
    return CodexConfig(cwd=str(cwd), env=env)


@contextmanager
def _runtime(home: Path, cwd: Path) -> Iterator[tuple[asyncio.Runner, AsyncCodex]]:
    """同步 Worker 独占一个短生命周期事件循环。超时或离开上下文都关闭运行时。"""
    with asyncio.Runner() as runner:
        client = AsyncCodex(_config(home, cwd))
        try:
            yield runner, client
        finally:
            # 关闭失败不得覆盖宿主的租约异常、原始调用失败或已确认的成功回执。
            try:
                runner.run(client.close())
            except _RUNTIME_ERRORS as exc:
                logging.getLogger(__name__).error("关闭 Codex 运行时失败\n%s", exception_trace(exc))


@dataclass(frozen=True, kw_only=True)
class CodexAgentClient:
    profile: str
    model: str
    home_root: Path
    workspace_root: Path
    request_timeout_seconds: int
    permission_mode: PermissionMode = PermissionMode.READ_ONLY

    @property
    def timeout_ms(self) -> int:
        return self.request_timeout_seconds * 1000

    def initialize(self, *, separate_from: Path | None = None) -> None:
        try:
            for path in (self.workspace_root, self.home_root):
                if path.is_symlink():
                    raise SetupError("Codex 目录不能为符号链接")
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise SetupError("无法初始化 Codex 工作目录") from exc

    def health_check(self) -> Probe:
        """只读取当前专用运行时的登录状态与模型目录，禁止使用测试 prompt 探活。"""
        async def probe(sdk: AsyncCodex) -> Probe:
            account = await sdk.account()
            if account.requires_openai_auth and not account.account:
                return Probe(False, "Codex 独立运行目录尚未完成认证")
            models = await sdk.models()
            if self.model not in {item.model for item in models.data}:
                return Probe(False, "Codex 模型目录不包含当前配置的模型")
            return Probe(True, "Codex 认证和模型检查通过")

        try:
            with _runtime(self.home_root, self.workspace_root) as (runner, sdk):
                return runner.run(asyncio.wait_for(probe(sdk), timeout=min(15, self.request_timeout_seconds)))
        except _RUNTIME_ERRORS as exc:
            return Probe(False, f"Codex 检查失败，{type(exc).__name__}",
                         retryable=isinstance(exc, TimeoutError), probe_trace=exception_trace(exc))

    def validate_input(self, prompt: str) -> None:
        if not prompt.strip() or prompt.lstrip().startswith("/"):
            raise ValueError("Codex 只接受普通业务输入")

    @contextmanager
    def open(self, *, scope: SessionScope, external_session_id: str | None) -> Iterator[AgentSession]:
        cwd = scope.workspace
        if cwd is None:
            try:
                cwd = self.workspace_root / str(UUID(scope.namespace))
                if cwd.is_symlink():
                    raise SessionError("Codex 工作目录不能为符号链接")
                cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError as exc:
                raise SessionError("无法创建 Codex 会话工作目录") from exc
        # 仅允许两个受控沙箱。deny_all 拒绝额外审批请求，禁止自动提升沙箱权限。
        sandbox = Sandbox(PermissionMode(self.permission_mode).value)
        with _runtime(self.home_root, cwd) as (runner, sdk):
            try:
                if external_session_id is None:
                    opening = sdk.thread_start(cwd=str(cwd), model=self.model, sandbox=sandbox,
                                               approval_mode=ApprovalMode.deny_all)
                else:
                    opening = sdk.thread_resume(external_session_id, cwd=str(cwd), model=self.model,
                                                sandbox=sandbox, approval_mode=ApprovalMode.deny_all)
                thread = runner.run(asyncio.wait_for(opening, self.request_timeout_seconds))
            except _RUNTIME_ERRORS as exc:
                raise SessionError(f"Codex 打开会话失败，{type(exc).__name__}") from exc
            if not thread.id or external_session_id not in (None, thread.id):
                raise SessionError("Codex 线程与原绑定不符")
            yield _Session(self, runner, thread, external_session_id is None)


@dataclass
class _Session:
    client: CodexAgentClient
    runner: asyncio.Runner
    thread: AsyncThread
    fresh: bool

    @property
    def external_session_id(self) -> str:
        return self.thread.id

    def _usage(self, result: TurnResult, call: Invocation) -> UsageBatch:
        """只在全新线程首轮使用 total。last 仅代表最后一次响应，不能当作整轮成本。"""
        counts = result.usage.total
        cached = counts.cached_input_tokens
        written = counts.cache_write_input_tokens
        if written is None or written != 0:
            # SDK 未确认写入与输入的包含关系，先保留总量。
            uncached = cached = written = None
        else:
            uncached = counts.input_tokens - cached
        item = ModelUsage(
            source_call_id="@turn", provider="codex", model=self.client.model,
            created_at=db_time(int(time() * 1000)), duration_ms=result.duration_ms,
            input_tokens=uncached, cache_read_tokens=cached, cache_write_tokens=written,
            output_tokens=counts.output_tokens, total_tokens=counts.total_tokens,
        )
        return UsageBatch(invocation_id=call.invocation_id, granularity=Granularity.TURN,
                          expected_count=1, records=(item,))

    def run(self, call: Invocation, *, prompt: str) -> AgentResult:
        self.client.validate_input(prompt)
        if call.profile != self.client.profile or call.timeout_ms <= 0:
            raise SetupError("Codex 调用配置不匹配或剩余时间不足")
        first, self.fresh = self.fresh, False
        with trace_call(call):
            try:
                task = self.thread.run(prompt, model=self.client.model, approval_mode=ApprovalMode.deny_all,
                                       sandbox=Sandbox(PermissionMode(self.client.permission_mode).value))
                result = self.runner.run(asyncio.wait_for(task, min(call.timeout_ms, self.client.timeout_ms) / 1000))
            except _RUNTIME_ERRORS as exc:
                raise CallError.interrupted("Codex", exc) from exc
            usage = (extract_usage(call, lambda: self._usage(result, call))
                     if first and result.usage is not None else None)
            if result.status.value != "completed":
                raise CallError(Failure(FailureKind.INTERRUPTED, "Codex 未完成", "interrupted"), usage=usage)
            if not result.id.strip() or not result.final_response or not result.final_response.strip():
                raise CallError.invalid("Codex 回执缺少轮次或最终回答", usage=usage)
            return AgentResult(text=result.final_response, model=self.client.model, usage=usage,
                               external_session_id=self.thread.id, external_turn_id=result.id)


def codex_messages(*, home: Path, session_id: str, turn_id: str,
                   authorize: Callable[[Path], bool]) -> list[TurnMessage]:
    """只用 thread/read 查询已保存的指定轮次，跳过内部推理、系统信息和非文本输出。"""
    if not home.is_dir() or home.is_symlink():
        raise ValueError("找不到受控 Codex 目录")
    try:
        with _runtime(home, home) as (runner, sdk):
            response = runner.run(asyncio.wait_for(AsyncThread(sdk, session_id).read(include_turns=True), 15))
    except _RUNTIME_ERRORS as exc:
        raise SessionError("无法读取 Codex 会话") from exc
    thread = response.thread
    if thread.id != session_id or not authorize(Path(thread.cwd.root)):
        raise ValueError("Codex 会话或工作区不匹配")
    rows = [turn for turn in thread.turns if turn.id == turn_id]
    if len(rows) != 1 or rows[0].status.value != "completed":
        raise ValueError("未找到唯一完整的 Codex 轮次")
    visible = []
    for position, item in enumerate(rows[0].items):
        value = item.root
        if value.type == "agentMessage":
            visible.append(TurnMessage(position, "assistant", value.text))
        elif value.type == "userMessage":
            text = "\n".join(v.root.text for v in value.content if v.root.type == "text")
            if text:
                visible.append(TurnMessage(position, "user", text))
    return visible
