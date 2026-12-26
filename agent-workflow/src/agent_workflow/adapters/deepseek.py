"""DeepSeek Harness 适配器。官方 SDK 自己运行 Agent Loop，不再调用自研 engine.run。"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from deepseek_harness import DeepSeekHarness, RunResult
from deepseek_harness.errors import HarnessError
from deepseek_harness_runtime import resolve_bundled_launch_args

from ..config import DeepSeekProfile, PermissionMode
from ..workflow.entities import AttemptErrorCode, WorkflowRun, WorkflowStep
from ..workflow.errors import ConfigurationError, HarnessFailure
from ..workflow.executor import CandidateReader, confirm_result, interrupted_input
from ..workflow.health import check_model_service
from ..workflow.runner import AgentResult, AttemptInterrupted, HealthCheckResult
from ..workflow.turn_store import ExecutionJournal


def _failure_reason(result: RunResult) -> tuple[str, str]:
    """只读取最终 turn/end 的安全字段。中途重试的错误不能代表最后结果。

    返回值会出现在看板和日志中。禁止拼接模型正文、错误原文、请求头或整个事件。
    此处只解释原因，不修改执行日志或推断本次输入能否重发。
    """
    allowed = ("error", "cancelled", "canceled", "interrupted", "timeout", "failed", "max_steps")
    finish_reason = result.finish_reason if result.finish_reason in allowed else "unknown"
    reason = finish_reason
    for event in reversed(result.events):
        if event.get("type") != "turn/end":
            continue
        data = event.get("data")
        terminal = data.get("reason") if isinstance(data, dict) else None
        error = terminal.get("error") if isinstance(terminal, dict) else None
        if isinstance(error, dict):
            code, status = error.get("code"), error.get("status")
            if code in ("AUTH", "RATE_LIMIT", "TIMEOUT", "NETWORK", "PERMISSION_DENIED"):
                reason += f"，错误码={code}"
            if type(status) is int and 400 <= status <= 599:
                reason += f"，HTTP {status}"
        break
    return finish_reason, reason


def _task_dir(root: Path, session_id: str) -> Path:
    """只使用入队时生成的 UUID。任务标题、仓库名称和模型输出不能决定本机路径。"""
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
class DeepSeekHarnessExecutor:
    """实现 AgentExecutor。每次关闭子进程，跨进程靠持久目录和外部会话 ID 恢复。"""

    profile: DeepSeekProfile
    journal: ExecutionJournal
    now_ms: Callable[[], int]
    candidates: CandidateReader | None = None

    def initialize(self) -> None:
        """只检查本机依赖。领取后才能确定工单对应的 dsh_home 和工作区。"""
        # 用官方运行时自己的解析器检查当前平台的可执行文件、辅助程序和资源。
        # 不启动共享子进程，不为健康检查创建空 Session。
        try:
            resolve_bundled_launch_args()
        except (OSError, ValueError) as exc:
            raise ConfigurationError(f"DeepSeek 运行时不可用，请检查安装和启动模式，{type(exc).__name__}") from exc
        for root in (self.profile.home_root, self.profile.workspace_root):
            try:
                root.mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError as exc:
                raise ConfigurationError(f"无法创建 DeepSeek 运行时目录或工作区，{type(exc).__name__}") from exc
            if not os.access(root, os.W_OK | os.X_OK):
                raise ConfigurationError("DeepSeek 运行时目录或工作区不可写")

    def health_check(self) -> HealthCheckResult:
        """与 SDK 读取同一组环境变量，探测模型列表，不运行 Agent。"""
        return check_model_service(
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            api_key_env="DEEPSEEK_API_KEY", model=self.profile.model,
            timeout=self.profile.request_timeout_seconds,
        )

    def close(self) -> None:
        """每次执行的 with 已关闭专属 SDK 子进程，执行器本身没有常驻资源。"""

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """一次已领取的 EXECUTE 只提交一条业务输入，不允许前端切换原生权限。"""
        if run.harness_profile != self.profile.name or step.run_id != run.run_id:
            raise ValueError("任务与执行配置或步骤不匹配")
        if not prompt.strip() or prompt.lstrip().startswith("/"):
            raise ValueError("任务输入必须是普通文本，不能直接执行 Harness 命令")
        try:
            return self._run(run, step, prompt)
        except (HarnessError, TimeoutError, OSError) as exc:
            # 官方异常可能携带原始响应或本机路径。上层只得到可展示的通用说明。
            raise HarnessFailure(f"DeepSeek 运行中断，原因类型={type(exc).__name__}，请核对执行记录") from exc

    def _run(self, run: WorkflowRun, step: WorkflowStep, prompt: str) -> AgentResult:
        home = _task_dir(self.profile.home_root, run.session_id)
        workspace = _task_dir(self.profile.workspace_root, run.session_id)
        # 新会话在创建时确定权限。仅给本次 SDK 子进程注入预设，不改变进程全局环境，
        # 也不从任务内容或前端参数读取。独立工作区初始为空，不自动复制宿主仓库。
        mode = PermissionMode(self.profile.permission_mode).value
        with DeepSeekHarness(
            dsh_home=str(home), cwd=str(workspace), model=self.profile.model,
            request_timeout_seconds=self.profile.request_timeout_seconds,
            env={"DSH_PERMISSION_MODE": mode},
        ) as sdk:
            if run.external_session_id is None:
                session = sdk.start_session()
            else:
                # 旧会话可能已保存另一种权限，恢复时再次明确指定当前策略。
                # 恢复失败必须报错，不能创建新会话绕过旧历史。
                session = sdk.resume_session(run.external_session_id, {"permission_mode": mode})

            # 先登记，再复核执行权。权限已在初始化时设置，新会话与恢复会话共用这一条路径。
            invocation = self.journal.begin(run, step, session.id, prompt, self.now_ms)
            self.journal.check_before_input(run, step, self.now_ms)
            # 只捕获提交业务输入时的 SDK 故障。失租、数据库错误或后续核验失败
            # 不代表 Agent 执行失败，不能把已经确认的成功改写成可重试失败。
            try:
                result = session.run(prompt)
            except (HarnessError, TimeoutError, OSError) as exc:
                raise interrupted_input(invocation, "DeepSeek", exc) from exc
            # 聊天补全的 stop 与 Harness 的 completed 属于不同层次。
            if result.session_id != session.id:
                raise AttemptInterrupted.unknown(invocation, "DeepSeek 返回的会话编号与当前句柄不符")
            if result.finish_reason != "completed":
                finish_reason, reason = _failure_reason(result)
                # 单个模型请求失败不能排除本轮先前已经调用写工具。没有明确证明就暂停。
                code = AttemptErrorCode.TIMEOUT if finish_reason == "timeout" else AttemptErrorCode.INTERRUPTED
                raise AttemptInterrupted.unknown(invocation, f"DeepSeek 未完成，结束原因={reason}",
                                                 code=code, finish_reason=finish_reason)
            if not result.final_response or not result.final_response.strip():
                raise AttemptInterrupted.unknown(invocation, "DeepSeek 最终回答为空")
            return confirm_result(
                self, run, step, invocation, session_id=result.session_id, answer=result.final_response,
                external_turn=_external_turn(result), clock=self.now_ms,
            )
