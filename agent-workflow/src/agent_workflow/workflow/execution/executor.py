"""在 Workflow 与自研 SDK 之间转换输入和结果。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agent_harness import AgentHarness

    # 日志由启动入口注入。导入执行协议时无需加载 SQLite 实现。
    from ..persistence.turn_store import ExecutionJournal

from ...adapters.usage import observe_usage
from ...metering import UsageBatch, UsageRecorder
from ..domain.entities import AttemptErrorCode, Candidate, WorkflowRun, WorkflowStep
from ..domain.errors import ConfigurationError, ExecutionInterrupted
from .contracts import AgentResult, AttemptInterrupted, HealthCheckResult
from .health import check_model_service


class CandidateReader(Protocol):
    """从本步骤的受控工作区取证。首轮练习可以先不提供读取器。"""

    def find(self, run: WorkflowRun, step: WorkflowStep) -> Candidate | None:
        """核对仓库、任务号、步骤号与真实提交。未产出可验证的候选时返回 None。

        本次修复只认本步骤产出的候选。不得借用任务原有的旧提交，不从模型的
        自然语言提取 SHA，也不把用户输入的仓库别名直接解释成本机文件路径。
        """
        ...


@runtime_checkable
class CandidateWriter(CandidateReader, Protocol):
    """提交和读取分开。接管代码只允许调用 find，不能再生成一次提交。"""

    def commit(self, run: WorkflowRun, step: WorkflowStep, tree: Path) -> None: ...


@runtime_checkable
class JournaledExecutor(Protocol):
    """可恢复执行器的附加约定。所有业务输入必须先 begin，Worker 和适配器共享同一份日志。"""

    @property
    def journal(self) -> "ExecutionJournal":
        """登记业务输入时使用的日志，接管与写入失败原因也应使用它。"""
        ...

    @property
    def candidates(self) -> CandidateReader | None:
        """用于独立核验本步产物。未配置时不允许自动采纳旧成功。"""
        ...


def verified_candidate(reader: CandidateReader | None, run: WorkflowRun, step: WorkflowStep) -> Candidate | None:
    """成功和接管共用同一条只读取证路径。找不到可靠证据时，禁止复用旧提交。"""
    if reader is None:
        return None
    candidate = reader.find(run, step)
    if candidate is None or candidate.candidate_sha == run.candidate_sha:
        return None
    try:
        candidate.validate(run.run_id, step.step_id)
    except ValueError:
        # 仅拒绝格式或归属不符的证据。读取器本身的故障应向上传播。
        return None
    return candidate


def confirm_result(executor: JournaledExecutor, run: WorkflowRun, step: WorkflowStep, invocation: str, *,
                   session_id: str, answer: str, clock: Callable[[], int],
                   turn_id: str | None = None, external_turn: int | None = None) -> AgentResult:
    """两种 SDK 共用同一条成功路径。先在事务外核对 Git，再一次提交轮次、会话与引用。"""
    candidate = None
    try:
        workspace = getattr(executor, "workspace", None)
        if workspace is not None and isinstance(executor.candidates, CandidateWriter):
            executor.candidates.commit(run, step, workspace)
        candidate = verified_candidate(executor.candidates, run, step)
    finally:
        # SDK 成功与 Git 取证是两件事。即使读取器抛异常，仍记录已完成的轮次，
        # 保留空引用且让原异常继续传播。后来接管的 Worker 不能把它当作从未执行。
        confirmed = executor.journal.complete(
            run, step, invocation, session_id=session_id, answer=answer, clock=clock,
            turn_id=turn_id, external_turn=external_turn, finish_reason="completed",
            result_ref=candidate.result_ref if candidate is not None else None,
        )
    return AgentResult(turn_id=confirmed, answer=answer, candidate=candidate)


def interrupted_input(invocation: str, provider: str, exc: Exception) -> AttemptInterrupted:
    """发送后失联不能证明工具没有执行。只传递异常类型，禁止把 SDK 原始响应写进看板。"""
    reason = exc.__cause__ or exc
    if isinstance(reason, TimeoutError):
        code = AttemptErrorCode.TIMEOUT
    elif isinstance(reason, OSError):
        code = AttemptErrorCode.DISCONNECTED
    else:
        code = AttemptErrorCode.INTERRUPTED
    return AttemptInterrupted.unknown(
        invocation, f"{provider} 调用中断，原因类型={type(reason).__name__}，请核对执行记录", code=code,
    )


@dataclass(frozen=True, kw_only=True)
class EngineAgentExecutor:
    """本地 SDK 适配器。这里读取自研配置和运行结果，Worker 只依赖 AgentExecutor。"""

    harness: "AgentHarness"
    journal: "ExecutionJournal"
    now_ms: Callable[[], int]
    workspace: Path | None = None
    candidates: CandidateReader | None = None
    recorder: UsageRecorder | None = None

    def initialize(self) -> None:
        """由自研 SDK 确认会话可以跨进程恢复，并与 Workflow 的数据库分开。"""
        try:
            self.harness.require_persistence(separate_from=self.journal.path)
        except ValueError as exc:
            raise ConfigurationError("自研 Harness 需要开启 SQLite 自动保存，并与工作流使用独立数据库") from exc

    def health_check(self) -> HealthCheckResult:
        """沿用自研 SDK 已加载的配置，不重新读取 TOML，不执行 decide 或工具。"""
        settings = self.harness.settings
        if not settings.session.database.is_file():
            return HealthCheckResult(False, "自研会话库不存在，请先离线初始化")
        if self.harness.model is not None:
            # 手写或离线模型由调用方直接注入，不能转而探测 TOML 里配置的付费服务。
            return HealthCheckResult(True, "会话库存在，已注入模型，跳过外部模型探测")
        config = settings.model
        if config.provider == "openai":
            # 当前项目保留了 OpenAIModel.decide 手写入口，避免领取后才失败。
            return HealthCheckResult(False, "自研 OpenAI 适配器的模型调用尚未实现")
        return check_model_service(base_url=config.base_url, api_key_env=config.api_key_env,
                                   model=config.model, timeout=config.timeout)

    def close(self) -> None:
        """自研 SDK 在每轮执行结束时已释放连接，当前不持有长期资源。"""

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """首次让 SDK 生成编号，后续只使用绑定的编号恢复，失败时不改用新会话。"""
        from agent_harness import FinishReason, HarnessError

        if not prompt.strip() or step.run_id != run.run_id:
            raise ValueError("输入为空或步骤不属于当前任务")
        try:
            if run.external_session_id is None:
                session = self.harness.start_session(workspace=self.workspace)
            else:
                session = self.harness.resume_session(run.external_session_id, workspace=self.workspace)
        except (HarnessError, TimeoutError, OSError) as exc:
            # 尚未登记调用，没有 invocation_id，只能报告步骤级中断。
            reason = type(exc.__cause__ or exc).__name__
            raise ExecutionInterrupted(f"自研 Agent 调用中断，原因类型={reason}，请核对执行记录") from exc

        invocation = self.journal.begin(run, step, session.id, prompt, self.now_ms)
        self.journal.check_before_input(run, step, self.now_ms)
        try:
            result = session.run(prompt)
        except (HarnessError, TimeoutError, OSError) as exc:
            raise interrupted_input(invocation, "自研 Agent", exc) from exc

        if result.session_id != session.id:
            raise AttemptInterrupted.unknown(invocation, "自研 SDK 返回的会话编号与当前句柄不符")
        # 已确认回执归属。即使本轮随后因超时或步数限制中止，已知用量仍有价值。
        if self.recorder is not None:
            from ...adapters.usage.local import LocalTurn, LocalUsageAdapter

            def collect() -> UsageBatch:
                config = self.harness.settings.model
                source = LocalTurn(provider=config.provider, model=config.model,
                                   at_ms=self.now_ms(), result=result)
                return LocalUsageAdapter().extract(source, invocation_id=invocation)

            observe_usage(self.recorder, invocation, collect)
        if result.finish_reason is not FinishReason.COMPLETED:
            reason = result.finish_reason.value if isinstance(result.finish_reason, FinishReason) else "unknown"
            code = AttemptErrorCode.TIMEOUT if reason == "timeout" else AttemptErrorCode.INTERRUPTED
            raise AttemptInterrupted.unknown(invocation, f"自研 Agent 未完成，结束原因={reason}",
                                             code=code, finish_reason=reason)
        if not result.turn_id or not result.turn_id.strip():
            raise AttemptInterrupted.unknown(invocation, "自研 SDK 缺少有效的轮次编号")
        if not result.final_response or not result.final_response.strip():
            raise AttemptInterrupted.unknown(invocation, "自研 Agent 最终回答为空")

        # SDK 已确认会话保存成功。工作流只写自己的映射和执行凭据，不读取 SDK 消息表。
        return confirm_result(
            self, run, step, invocation, session_id=result.session_id, turn_id=result.turn_id,
            answer=result.final_response, clock=self.now_ms,
        )
