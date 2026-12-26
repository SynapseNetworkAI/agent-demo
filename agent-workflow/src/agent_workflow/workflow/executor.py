"""在 Workflow 与自研 SDK 之间转换输入和结果。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_harness import AgentHarness

from .entities import Candidate, WorkflowRun, WorkflowStep
from .errors import ConfigurationError, ExecutionInterrupted
from .health import check_model_service
from .runner import AgentResult, HealthCheckResult
from .turn_store import ExecutionJournal


class CandidateReader(Protocol):
    """从本步骤的受控工作区取证。首轮练习可以先不提供读取器。"""

    def find(self, run: WorkflowRun, step: WorkflowStep) -> Candidate | None:
        """核对仓库、任务号、步骤号与真实提交。未产出可验证的候选时返回 None。

        本次修复只认本步骤产出的候选。不得借用任务原有的旧提交，不从模型的
        自然语言提取 SHA，也不把用户输入的仓库别名直接解释成本机文件路径。
        """
        ...


@dataclass(frozen=True, kw_only=True)
class EngineAgentExecutor:
    """本地 SDK 适配器。这里读取自研配置和运行结果，Worker 只依赖 AgentExecutor。"""

    harness: "AgentHarness"
    journal: ExecutionJournal
    now_ms: Callable[[], int]
    workspace: Path | None = None
    candidates: CandidateReader | None = None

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

            # 在发送提示词前留下意图。SDK 运行期间没有工作流数据库写锁。
            invocation = self.journal.begin(run, step, session.id, prompt, self.now_ms)
            # 日志练习 3。进入 run 后即使抛 TimeoutError，也可能已经写文件。
            # 用 invocation 关联脱敏的 UNKNOWN，不能把所有异常都标成可重试。
            result = session.run(prompt)
        except (HarnessError, TimeoutError, OSError) as exc:
            # SDK 可能已包装底层异常。只记录类型，原始异常链保留给本机调试器。
            reason = type(exc.__cause__ or exc).__name__
            raise ExecutionInterrupted(f"自研 Agent 调用中断，原因类型={reason}，请核对执行记录") from exc

        if result.session_id != session.id:
            raise ExecutionInterrupted("自研 SDK 返回的会话编号与当前句柄不符")
        if result.finish_reason is not FinishReason.COMPLETED:
            reason = result.finish_reason.value if isinstance(result.finish_reason, FinishReason) else "unknown"
            raise ExecutionInterrupted(f"自研 Agent 未完成，结束原因={reason}")
        if not result.turn_id or not result.turn_id.strip():
            raise ExecutionInterrupted("自研 SDK 缺少有效的轮次编号")
        if not result.final_response or not result.final_response.strip():
            raise ExecutionInterrupted("自研 Agent 最终回答为空")

        # SDK 已确认会话保存成功。工作流只写自己的映射和执行凭据，不读取 SDK 消息表。
        turn_id = self.journal.complete(
            run, step, invocation, session_id=result.session_id, turn_id=result.turn_id,
            answer=result.final_response, clock=self.now_ms,
        )
        # 完成确认以后读取 Git 失败，恢复时只重新核验候选，保留原 COMPLETED。
        candidate = self.candidates.find(run, step) if self.candidates is not None else None
        return AgentResult(turn_id=turn_id, answer=result.final_response, candidate=candidate)
