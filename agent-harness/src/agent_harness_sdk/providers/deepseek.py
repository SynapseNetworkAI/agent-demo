"""DeepSeek Harness 会话适配。应用给出受信权限与目录，SDK 独立运行 Agent Loop。"""

import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from deepseek_harness import DeepSeekHarness, RunResult
from deepseek_harness.api import Session
from deepseek_harness.errors import HarnessError
from deepseek_harness.models import Notification
from deepseek_harness_runtime import resolve_bundled_launch_args

from ..contracts import AgentResult, AgentSession, Invocation, PermissionMode, Probe, SessionScope
from ..errors import CallError, SessionError, SetupError
from ..health import check_model_service
from ..metering import UsageBatch
from ..metering.deepseek import DeepSeekUsageAdapter
from ..telemetry import extract_usage, trace_call
from .deepseek_failure import describe_failure


def _task_dir(root: Path, session_id: str) -> Path:
    """用宿主生成的 UUID 隔离归档。用户输入、仓库名称和模型输出不能决定路径。"""
    folder = root / str(UUID(session_id))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.resolve().parent != root.resolve():
        raise ValueError("工作目录必须直接位于受控根目录下")
    return folder


def _external_turn(result: RunResult) -> int | None:
    """官方运行时的 turn 编号只在该会话内有意义。没有时保留空值，绝不猜编号。"""
    for event in reversed(result.events):
        if event.get("type") == "turn/end":
            data = event.get("data")
            value = data.get("turn") if isinstance(data, dict) else None
            return value if type(value) is int else None
    return None


@dataclass(frozen=True, kw_only=True)
class DeepSeekAgentClient:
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
        """只检查本机依赖。打开会话时才能确定 dsh_home 和工作区。"""
        # 用官方运行时自己的解析器检查当前平台的可执行文件、辅助程序和资源。
        # 不启动共享子进程，不为健康检查创建空 Session。
        try:
            resolve_bundled_launch_args()
        except (OSError, ValueError) as exc:
            raise SetupError(f"DeepSeek 运行时不可用，请检查安装和启动模式，{type(exc).__name__}") from exc
        for root in (self.home_root, self.workspace_root):
            try:
                root.mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError as exc:
                raise SetupError(f"无法创建 DeepSeek 运行时目录或工作区，{type(exc).__name__}") from exc
            if not os.access(root, os.W_OK | os.X_OK):
                raise SetupError("DeepSeek 运行时目录或工作区不可写")

    def health_check(self) -> Probe:
        """与 SDK 读取同一组环境变量，探测模型列表，不运行 Agent。"""
        return check_model_service(
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            api_key_env="DEEPSEEK_API_KEY", model=self.model,
            timeout=self.request_timeout_seconds,
        )

    def validate_input(self, prompt: str) -> None:
        # SDK 把斜杠开头的内容当作命令。普通业务输入不能切换权限或操作其他会话。
        if not prompt.strip() or prompt.lstrip().startswith("/"):
            raise ValueError("任务输入必须是普通文本，不能直接执行 Harness 命令")

    @contextmanager
    def open(self, *, scope: SessionScope, external_session_id: str | None) -> Iterator[AgentSession]:
        """一次会话拥有独立运行时。恢复失败不得新建，会话退出时收回子进程。

        只在打开阶段转换 SDK 异常。yield 外的宿主可能因数据库、租约或 Git 异常中止，
        这些错误不能被重分类为模型错误。
        """
        with ExitStack() as stack:
            try:
                handle = self._start(stack, scope, external_session_id)
            except (HarnessError, OSError, TimeoutError) as exc:
                raise SessionError(f"DeepSeek 运行中断，原因类型={type(exc).__name__}，请核对执行记录") from exc
            if not handle.id or external_session_id not in (None, handle.id):
                raise SessionError("DeepSeek 会话编号与绑定不符")
            yield _Session(self, handle)

    def _start(self, stack: ExitStack, scope: SessionScope, external_id: str | None) -> Session:
        home = _task_dir(self.home_root, scope.namespace)
        workspace = scope.workspace or _task_dir(self.workspace_root, scope.namespace)
        # 新会话在创建时确定权限。仅给本次 SDK 子进程注入预设，不改变进程全局环境，
        # 也不从任务内容或前端参数读取。正式运行时 cwd 指向本次检出的隔离副本。
        mode = PermissionMode(self.permission_mode).value
        env = {"DSH_PERMISSION_MODE": mode}
        if scope.workspace is not None:
            # SDK 默认复制父进程环境，模型工具不应继承交付客户端的访问令牌与 SSH 代理。
            # 工作根目录可以位于另一个 Git 工程内。限制向上查找，避免工具误操作宿主仓库。
            env.update(HOME=str(home), GH_TOKEN="", GITHUB_TOKEN="", SSH_AUTH_SOCK="",
                       GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_SSH_COMMAND="false",
                       GH_CONFIG_DIR=str(home / "no-gh"), GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CEILING_DIRECTORIES=str(workspace.parent))
        sdk = stack.enter_context(DeepSeekHarness(
            dsh_home=str(home), cwd=str(workspace), model=self.model,
            request_timeout_seconds=self.request_timeout_seconds, env=env,
        ))
        if external_id is None:
            return sdk.start_session()
        # 恢复会话也要重新指定权限，不能沿用历史上更宽松的设置。
        return sdk.resume_session(external_id, {"permission_mode": mode})


@dataclass(frozen=True)
class _Session:
    client: DeepSeekAgentClient
    handle: Session

    @property
    def external_session_id(self) -> str:
        return self.handle.id

    def run(self, call: Invocation, *, prompt: str) -> AgentResult:
        self.client.validate_input(prompt)
        if call.profile != self.client.profile or call.timeout_ms < self.client.timeout_ms:
            raise SetupError("DeepSeek 配置不符或剩余时限不足以启动会话调用")
        with trace_call(call):
            pending: list[dict] = []
            has_children = False

            def on_notification(note: Notification) -> None:
                """仅收集本次根会话的响应，用于 SDK 没有返回完整结果时补记用量。"""
                nonlocal has_children
                if note.method != "session.event":
                    return
                if note.payload.get("sessionId") != self.external_session_id:
                    # 其他会话的模型和计费归属尚未核实。保留根会话明细，整次尝试标记为采集不完整。
                    has_children = True
                    return
                event = note.payload.get("event")
                if isinstance(event, dict) and event.get("type") == "assistant/message":
                    pending.append(event)

            def collect(events: list[dict], *, complete: bool) -> UsageBatch | None:
                # 正常路径只解析本轮结果。只有 SDK 没有返回结果时才使用先前收集的通知。
                return extract_usage(call, lambda: DeepSeekUsageAdapter().from_events(
                    events, session_id=self.external_session_id, invocation_id=call.invocation_id,
                    model=self.client.model, complete=complete and not has_children,
                ))

            try:
                result = self.handle.run(prompt, on_notification=on_notification)
            except (HarnessError, TimeoutError, OSError) as exc:
                raise CallError.interrupted("DeepSeek", exc, usage=collect(pending, complete=False)) from exc
            if result.session_id != self.external_session_id:
                raise CallError.invalid("DeepSeek 返回的会话编号与当前句柄不符")
            usage = collect(result.events, complete=result.finish_reason == "completed")
            if result.finish_reason != "completed":
                failure = describe_failure(result.events, result.finish_reason, self.client.model)
                raise CallError(failure, usage=usage)
            if not result.final_response or not result.final_response.strip():
                raise CallError.invalid("DeepSeek 最终回答为空", usage=usage)
            return AgentResult(text=result.final_response, model=self.client.model, usage=usage,
                               external_session_id=result.session_id, external_turn_id=None,
                               external_turn=_external_turn(result))
