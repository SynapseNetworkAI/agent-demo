"""在 Workflow 与自研 SDK 之间转换输入和结果。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_harness import Harness

from .entities import Candidate, WorkflowRun, WorkflowStep
from .runner import AgentResult, ExecutionInterrupted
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
    """本地 SDK 适配器。Workflow 仅依赖公开的会话操作和 RunResult。"""

    harness: "Harness"
    journal: ExecutionJournal
    now_ms: Callable[[], int]
    workspace: Path | None = None
    candidates: CandidateReader | None = None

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
            raise ExecutionInterrupted("自研 Agent 调用中断，请核对 SDK 会话和执行记录") from exc

        if (result.finish_reason is not FinishReason.COMPLETED or result.session_id != session.id
                or not result.turn_id or not result.turn_id.strip() or not result.final_response.strip()):
            raise ExecutionInterrupted("自研 Agent 未返回匹配的完整轮次，已暂停执行")

        # SDK 已确认会话保存成功。工作流只写自己的映射和执行凭据，不读取 SDK 消息表。
        turn_id = self.journal.complete(
            run, step, invocation, session_id=result.session_id, turn_id=result.turn_id,
            answer=result.final_response, clock=self.now_ms,
        )
        # 完成确认以后读取 Git 失败，恢复时只重新核验候选，保留原 COMPLETED。
        candidate = self.candidates.find(run, step) if self.candidates is not None else None
        return AgentResult(turn_id=turn_id, answer=result.final_response, candidate=candidate)
