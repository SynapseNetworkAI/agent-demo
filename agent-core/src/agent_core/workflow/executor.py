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
        # 手写 E · 先写下方的 _turn_id，再用 tests.workflow.executor_lab.EngineExecutorTests 调试。
        # 对照 docs/workflow-process.md 的 E 节。以下 1、2 在 with 前，3、4 在 with 内，5 在退出后。

        # 1. 选择本次调用的模型。测试已注入 self.model，直接复用才能离线运行。
        #    仅当它为 None 时，使用 models/factory.py 的 create_model 和上面列出的两个参数。
        #    这个类是冻结的 dataclass，用局部变量 model 接收选择结果，别给 self.model 重新赋值。

        # 2. 用 self.settings.session 构造 SessionManager。准备进入两个上下文：
        #    先按 run.session_id 打开会话，再用同一个 model 和 self.settings 打开 ContextManager。
        #    修复步骤沿用原会话。例如 execute-2 仍打开 s17，才能读到 execute-1 留下的对话。
        #    参考 engine.py 的 run_from_config，但这里需要直接访问会话，并复用传入的配置和工具。

        # 3. 在 with 内先记录 start，即此刻的 session.message_count。随后只调用一次 engine.run。
        #    形参 run 已代表工单，按模块名访问 engine.run 可避免与同名函数混淆。
        #    前三个实参依次是 prompt、选好的 model、self.registry.tools() 返回的可执行函数映射。
        #    关键字 max_steps 和 timeout 取自 self.settings.agent，session 和 context_manager
        #    传入刚打开的两个对象。引擎自己追加 user、生成轮次号、循环调用模型和工具。

        # 4. 把引擎返回的字符串留作 answer。仍在 with 内调用 _turn_id，按关键字传入 start。
        #    断点：已有 2 条消息时，经历一次 Call 和一次 Answer 后应有 6 条，新增 4 条同属 t2。
        #    引擎或轮次校验抛错就让异常传出，SessionManager 会跳过自动保存。

        # 5. 退出整个 with 后再查候选。SQLite 开启 auto_save 时，退出会话才提交新增消息。
        #    保存失败应直接传出异常。若把 find 放进 with 内的 return 表达式，它会先于保存执行。
        #    有 self.candidates 时用 find(run, step) 查询本步骤的提交，否则 candidate 为 None。
        #    最后按字段名组装 AgentResult，带回 turn_id、answer、candidate。由 Worker 决定事件。
        raise NotImplementedError("练习 14：将一次执行步骤接到 engine.run")

    @staticmethod
    def _turn_id(session: Session, *, start: int) -> str:
        """从 session.snapshot(start) 识别本次调用实际生成的轮次编号。

        start 是本轮追加前的消息总数。检查新增片段非空，第一条为 user，
        所有新增消息共用同一非空轮次号，并以最终回答结束。异常时明确报错。
        不能从整段历史的第一条消息取编号，也不能临时生成另一个 UUID。
        """
        # 先跑 tests.workflow.executor_lab.TurnIdTests，这一步只需要内存会话。
        # 1. session.snapshot(start) 从下标 start 取到末尾。start=2 表示跳过旧的两条消息。
        #    用原始会话取新增片段，ContextManager.build 选择的模型输入可能已经裁剪过。
        # 2. 先判断片段是否为空，再读首条消息的 turn_id。无消息或缺少编号时抛出 ValueError。
        # 3. 复用 session/store.py 的 validate_turn，传入该编号和整个新增片段。
        #    它检查问题、工具请求与结果的配对、最终回答和轮次一致性，异常时会抛出 ValueError。
        #    校验通过后返回刚才读到的编号。不能固定取最后两条，否则会漏掉中间的工具消息。
        raise NotImplementedError("练习 14：识别本轮消息")
