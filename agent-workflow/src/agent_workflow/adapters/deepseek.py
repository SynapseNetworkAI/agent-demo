"""DeepSeek Harness 适配器。官方 SDK 自己运行 Agent Loop，不再调用自研 engine.run。"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from deepseek_harness import DeepSeekHarness, RunResult
from deepseek_harness.errors import HarnessError
from deepseek_harness.models import Notification
from deepseek_harness_runtime import resolve_bundled_launch_args

from ..config import DeepSeekProfile, PermissionMode
from ..metering import UsageRecorder
from .usage import observe_usage
from .usage.deepseek import DeepSeekUsageAdapter
from ..workflow.domain.entities import WorkflowRun, WorkflowStep
from ..workflow.domain.errors import ConfigurationError, HarnessFailure
from ..workflow.execution.executor import CandidateReader, confirm_result, interrupted_input
from ..workflow.execution.health import check_model_service
from ..workflow.execution.contracts import AgentResult, AttemptInterrupted, HealthCheckResult
from ..workflow.persistence.turn_store import ExecutionJournal
from .deepseek_failure import describe_failure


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
    recorder: UsageRecorder | None = None
    workspace: Path | None = None  # 单次领取的隔离工作树。在 SDK 退出后由工作区管理器回收。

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
        # 先校验任务、步骤和配置的归属，避免拿另一张工单的提示词恢复本任务的会话。
        if run.harness_profile != self.profile.name or step.run_id != run.run_id:
            raise ValueError("任务与执行配置或步骤不匹配")
        # SDK 把斜杠开头的内容当成控制命令。去掉前导空白后再判断，防止任务文本改变权限。
        if not prompt.strip() or prompt.lstrip().startswith("/"):
            raise ValueError("任务输入必须是普通文本，不能直接执行 Harness 命令")
        try:
            return self._run(run, step, prompt)
        except (HarnessError, TimeoutError, OSError) as exc:
            # 官方异常可能携带原始响应或本机路径。上层只得到可展示的通用说明。
            raise HarnessFailure(f"DeepSeek 运行中断，原因类型={type(exc).__name__}，请核对执行记录") from exc

    def _run(self, run: WorkflowRun, step: WorkflowStep, prompt: str) -> AgentResult:
        """在一次步骤租约下运行一轮对话，将 SDK 回执转换为工作流可核实的结果。"""
        # 同一工单用 Workflow 的 session_id 定位归档目录，目录中可以有多个独立的 SDK 会话。
        # 实际改代码时使用本次领取的工作树，接管者和旧 Worker 不共用同一份文件。
        home = _task_dir(self.profile.home_root, run.session_id)
        workspace = self.workspace or _task_dir(self.profile.workspace_root, run.session_id)
        # 新会话在创建时确定权限。仅给本次 SDK 子进程注入预设，不改变进程全局环境，
        # 也不从任务内容或前端参数读取。正式运行时 cwd 指向本次检出的隔离副本。
        mode = PermissionMode(self.profile.permission_mode).value
        env = {"DSH_PERMISSION_MODE": mode}
        if self.workspace is not None:
            # SDK 默认复制父进程环境，模型工具不应继承交付客户端的访问令牌与 SSH 代理。
            # 工作根目录可以位于另一个 Git 工程内。限制向上查找，避免工具误操作宿主仓库。
            env.update(HOME=str(home), GH_TOKEN="", GITHUB_TOKEN="", SSH_AUTH_SOCK="",
                       GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_SSH_COMMAND="false",
                       GH_CONFIG_DIR=str(home / "no-gh"), GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CEILING_DIRECTORIES=str(workspace.parent))
        with DeepSeekHarness(
            dsh_home=str(home), cwd=str(workspace), model=self.profile.model,
            request_timeout_seconds=self.profile.request_timeout_seconds,
            env=env,
        ) as sdk:
            # 当前步骤没有外部绑定时由 SDK 创建会话，例如进入独立测试阶段。
            # 已绑定时只用 external_session_id 恢复，不能把工单的本地 UUID 当成 SDK 会话编号。
            if run.external_session_id is None:
                session = sdk.start_session()
            else:
                # 旧会话可能已保存另一种权限，恢复时再次明确指定当前策略。
                # 恢复失败必须报错，不能创建新会话绕过旧历史。
                session = sdk.resume_session(run.external_session_id, {"permission_mode": mode})

            # 先登记，再复核执行权。权限已在初始化时设置，新会话与恢复会话共用这一条路径。
            invocation = self.journal.begin(run, step, session.id, prompt, self.now_ms)
            # 启动或恢复 SDK 期间租约可能已经失效。登记尝试后，在发送有副作用的输入前再查一次。
            self.journal.check_before_input(run, step, self.now_ms)
            # SDK 若中途抛错就没有 RunResult。回调只缓存在本次输入内，绝不逐条写库。
            # 正常返回只解析 result.events，避免把同一响应的事件和通知重复计入。
            pending: list[dict] = []
            has_children = False

            def on_notification(note: Notification) -> None:
                """仅收集本次根会话的响应，用于 SDK 没有返回完整结果时补记用量。"""
                nonlocal has_children
                if note.method != "session.event":
                    return
                if note.payload.get("sessionId") != session.id:
                    # 其他会话的模型和计费归属尚未核实。保留根会话明细，整次尝试标记为采集不完整。
                    has_children = True
                    return
                event = note.payload.get("event")
                if isinstance(event, dict) and event.get("type") == "assistant/message":
                    pending.append(event)

            def record(events: list[dict], *, complete: bool) -> None:
                """将收到的事件按本次调用编号汇成一批，计量故障由 observe_usage 单独记录。"""
                if self.recorder is not None:
                    observe_usage(self.recorder, invocation, lambda: DeepSeekUsageAdapter().from_events(
                        events, session_id=session.id, invocation_id=invocation,
                        model=self.profile.model, complete=complete and not has_children,
                    ))

            try:
                result = session.run(prompt, on_notification=on_notification)
            except (HarnessError, TimeoutError, OSError) as exc:
                # 超时前可能已执行工具并消耗 Token。只登记已收到的通知，交给上层核实执行结果。
                record(pending, complete=False)
                raise interrupted_input(invocation, "DeepSeek", exc) from exc
            # 聊天补全的 stop 与 Harness 的 completed 属于不同层次。
            if result.session_id != session.id:
                raise AttemptInterrupted.unknown(invocation, "DeepSeek 返回的会话编号与当前句柄不符")
            # 必须先确认会话归属。错误结束也可能已经产生多次调用，先记录可信明细。
            record(result.events, complete=result.finish_reason == "completed")
            if result.finish_reason != "completed":
                failure = describe_failure(result.events, result.finish_reason, self.profile.model)
                raise AttemptInterrupted(invocation, failure)
            if not result.final_response or not result.final_response.strip():
                raise AttemptInterrupted.unknown(invocation, "DeepSeek 最终回答为空")
            # 到这里已确认 SDK 正常结束且回答非空。提交是否存在由共用的 Git 取证流程核对，
            # 再由执行日志关联本次尝试、外部会话和轮次，供 Worker 接管或回放。
            return confirm_result(
                self, run, step, invocation, session_id=result.session_id, answer=result.final_response,
                external_turn=_external_turn(result), clock=self.now_ms,
            )
