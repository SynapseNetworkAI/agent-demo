"""把一次 EXECUTE 工作适配成一次已有的 engine.run。此处仅定义接口与手写位置。"""

from dataclasses import dataclass
from typing import Protocol

from ..config import Settings
from ..contracts import Model
from ..session import Session
from ..tools.registry import ToolRegistry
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
    """AgentExecutor 的具体手写骨架，保持与模型供应商解耦。

    使用同一份工具注册表构造模型与可执行工具映射。真实工作区工具以后按任务
    隔离，本对象中的依赖只在其授权范围内使用。构造对象不会打开会话或请求模型。
    """

    settings: Settings
    registry: ToolRegistry
    # 允许外部注入模型。未注入时在 execute 真正需要调用引擎时再按配置创建，
    # 这样仅查询队列、领取和核对租约不会加载分词器或要求提供模型密钥。
    model: Model | None = None
    candidates: CandidateReader | None = None

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """输入领取后的任务与执行步骤，输出回答、真实轮次编号和可选候选。

        若 self.model 为空，调用 create_model(self.registry, self.settings.model)。
        参考 engine.run_from_config 的装配顺序，复用 run.session_id 打开主会话，
        再进入 ContextManager.open。调用 engine.run 前记录 session.message_count。
        引擎负责多轮模型决策与工具调用。它的返回值是 str，不能直接当作 AgentResult。

        从本次新增的消息提取 turn_id，正常退出上下文并确认会话已保存。再读取
        当前步骤的候选。没有候选仍可返回正常回答，由外层决定 EXECUTION_BLOCKED。
        异常退出或保存失败要交给外层处理，禁止把未提交的轮次标成执行成功。
        这里不调用 transition，不领取下一步，也不直接修改工作流表。
        """
        raise NotImplementedError("练习 14：将一次执行步骤接到 engine.run")

    @staticmethod
    def _turn_id(session: Session, *, start: int) -> str:
        """从 session.snapshot(start) 识别本次调用实际生成的轮次编号。

        start 是本轮追加前的消息总数。检查新增片段非空，第一条为 user，
        所有新增消息共用同一非空轮次号，并以最终回答结束。异常时明确报错。
        不能从整段历史的第一条消息取编号，也不能临时生成另一个 UUID。
        """
        raise NotImplementedError("练习 14：识别本轮消息")
