"""在 Workflow 与自研 SDK 之间转换输入和结果。"""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_harness import Harness

from .entities import Candidate, WorkflowRun, WorkflowStep
from .runner import AgentResult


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
    """对 Worker 实现 AgentExecutor，向下只依赖 Harness 的公开接口。

    工作流负责工单、步骤与候选提交。SDK 负责一次提问的会话、模型、工具循环和保存。
    测试可注入只实现 Harness.run 的替身，单独验证这层转换，不必启动真实模型。
    """

    harness: "Harness"  # 入口装配的本地 SDK。执行器无须知道模型供应商和 SQLite 配置。
    # 只接收调用方为本次执行分配的可信目录。未分配时传 None，不能把仓库别名当成本机路径。
    workspace: Path | None = None
    # 可选的独立证据来源。没有读取器时，保留对话结果，候选为空。
    candidates: CandidateReader | None = None

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """将一次已领取的 EXECUTE 交给 SDK，再把对话结果和工作区证据交给 Worker。

        先跑 tests.workflow.executor_lab.AdapterTests，只调试此方法。再跑 EngineExecutorTests
        检查真实会话落库顺序。此处不领取任务、不调用 transition，也不直接修改工作流表。
        """
        # 1. _build_prompt 已拼好完整提示词，原样转交一次。使用任务的 session_id，
        #    这样 execute-2 可以接着 execute-1 的会话提问。不要改用 run_id 或 step_id。
        #    SDK 的调用点如下，仅这一行涉及 SDK，返回的是 HarnessResult。
        #    result = self.harness.run(prompt, session_id=run.session_id, workspace=self.workspace)

        # 2. 若 SDK 抛错，直接传播，不能继续查候选或再跑一次。成功后核对 result.session_id
        #    与本任务一致、result.turn_id 不是空串或纯空白。异常结果在查候选前抛 ValueError。

        # 3. 若配置了 self.candidates，调用 find(run, step) 独立核实本步产出的提交。
        #    SDK 返回时已经退出会话上下文。未配置读取器或查不到候选时保留 None。
        #    即使回答写着“已提交”，也不能从文字提取 SHA 或复用上一步的候选。

        # 4. 按字段名组装 AgentResult。turn_id 和 answer 原样来自 SDK，candidate 来自上一步。
        #    Worker 的 _execute 再核对候选归属，决定 PATCH_READY 或 EXECUTION_BLOCKED。
        raise NotImplementedError("练习 E3：调用 Harness.run 并将结果转换为 AgentResult")
