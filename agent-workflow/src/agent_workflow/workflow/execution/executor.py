"""所有供应商共用的执行器。应用负责租约、执行凭据和独立核验 Git 产物。"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from agent_harness_sdk.contracts import AgentClient, Invocation, SessionScope
from agent_harness_sdk.errors import CallError, Failure, FailureKind, SessionError, SetupError
from agent_harness_sdk.metering import UsageBatch, UsageRecorder
from agent_harness_sdk.telemetry import observe_usage

from ..domain.entities import (
    AttemptErrorCode, AttemptFailure, AttemptStatus, Candidate, WorkflowRun, WorkflowStep,
)
from ..domain.errors import ConfigurationError, HarnessFailure
from .contracts import AgentResult, AttemptInterrupted, HealthCheckResult

if TYPE_CHECKING:
    from ..persistence.turn_store import ExecutionJournal

logger = logging.getLogger(__name__)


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
    """所有会话后端共用同一条成功路径。先在事务外核对 Git，再一次提交轮次、会话与引用。"""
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


def attempt_failure(failure: Failure) -> AttemptFailure:
    """公共层只描述事实。只有明确的首步拒绝可以标记 FAILED，是否再试由工作流决定。"""
    return AttemptFailure(
        status=AttemptStatus.FAILED if failure.kind is FailureKind.REJECTED else AttemptStatus.UNKNOWN,
        error_code=AttemptErrorCode(failure.kind.value), error_message=failure.message,
        finish_reason=failure.finish_reason,
    )


@dataclass(frozen=True, kw_only=True)
class HarnessExecutor:
    """每个 Worker 持有一个无会话状态的客户端。每次领取只替换隔离工作树与候选读取器。"""

    client: AgentClient
    journal: "ExecutionJournal"
    now_ms: Callable[[], int]
    workspace: Path | None = None
    candidates: CandidateReader | None = None
    recorder: UsageRecorder | None = None

    def initialize(self) -> None:
        try:
            self.client.initialize(separate_from=self.journal.path)
        except SetupError as exc:
            raise ConfigurationError(str(exc)) from exc

    def health_check(self) -> HealthCheckResult:
        probe = self.client.health_check()
        return HealthCheckResult(probe.healthy, probe.message, probe.retryable, probe.probe_trace)

    def close(self) -> None:
        """每次 open 的 with 负责释放资源，执行器不跨任务保留会话。"""

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        if run.harness_profile != self.client.profile or step.run_id != run.run_id:
            raise ValueError("任务与执行配置或步骤不匹配")
        self.client.validate_input(prompt)
        try:
            return self._run(run, step, prompt)
        except SessionError as exc:
            # 尚未发送输入。不能伪造一个本轮调用编号或在恢复失败后改用新会话。
            raise HarnessFailure(str(exc)) from exc

    def _record(self, invocation: str, usage: UsageBatch | None) -> None:
        if self.recorder is not None and usage is not None:
            observe_usage(self.recorder, invocation, lambda: usage, logger=logger)

    def _run(self, run: WorkflowRun, step: WorkflowStep, prompt: str) -> AgentResult:
        scope = SessionScope(run.session_id, self.workspace)
        with self.client.open(scope=scope, external_session_id=run.external_session_id) as session:
            # 打开运行时可能很慢。此时还未发送业务输入，取得真实会话号后再登记本次尝试。
            session_id = session.external_session_id
            invocation = self.journal.begin(run, step, session_id, prompt, self.now_ms)
            call = Invocation(trace_id=run.session_id, invocation_id=invocation,
                              profile=self.client.profile, timeout_ms=self.client.timeout_ms)
            # 紧邻发送复查 owner、epoch、截止时间和绑定。失败时原异常直接交给调度器。
            self.journal.check_before_input(run, step, self.now_ms)
            try:
                result = session.run(call, prompt=prompt)
            except CallError as exc:
                self._record(invocation, exc.usage)
                raise AttemptInterrupted(invocation, attempt_failure(exc.failure)) from (exc.__cause__ or exc)
            if result.external_session_id != session_id:
                raise AttemptInterrupted.unknown(invocation, "回执会话编号与当前句柄不符")
            self._record(invocation, result.usage)
            if not result.text.strip():
                raise AttemptInterrupted.unknown(invocation, "最终回答为空")
            # 只有执行器可以确认工作区提交。模型输出的 SHA 和自然语言不能充当交付证据。
            return confirm_result(
                self, run, step, invocation, session_id=session_id, answer=result.text, clock=self.now_ms,
                turn_id=result.external_turn_id, external_turn=result.external_turn,
            )
