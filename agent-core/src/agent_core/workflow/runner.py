"""工作流与引擎之间的接口。手写位置见 worker.py 和 executor.py，协议中不写业务逻辑。"""

from dataclasses import dataclass
from typing import Protocol

from .entities import Candidate, DeliveryOperation, VerificationReport, WorkflowRun, WorkflowStep


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentResult:
    """一次引擎调用的结果。answer 来自 run 返回值，turn_id 来自本轮消息，候选来自工作区。"""

    turn_id: str  # 从已完成的本轮消息提取，供 Worker 把执行步骤关联到真实对话。
    answer: str  # engine.run 返回的最终回答，原文保存在会话中。
    candidate: Candidate | None  # 工作区核实的本步提交。只有文本回答时可为空。


class AgentExecutor(Protocol):
    """只有这个适配器需要了解 engine.run 的入参、会话生命周期和工具注册方式。"""

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """一个 EXECUTE 步骤调用一次 engine.run，未来可参考 engine.run_from_config。

        1. 读取配置并选取受控工具和 Model，按 run.session_id 打开 Session。
        2. 记下 session.message_count，打开 ContextManager，将它和 Session 传入引擎。
        3. 引擎只返回回答字符串。从新增消息中的首条 user 消息读取真正的 turn_id。
        4. 正常退出会话上下文且保存成功后，核对该步骤工作区实际产生的候选。
        5. 回传结果给 Worker。没有候选时不得从自然语言猜测提交 SHA。

        本协议不持有数据库写锁，也不负责把任务状态改成 VERIFYING。
        """
        ...


class Verifier(Protocol):
    """独立核对指定版本，不能让生成候选的模型自行宣告通过。"""

    def verify(self, run: WorkflowRun, candidate: Candidate) -> VerificationReport:
        """按验收条件运行受控检查，报告绑定 run_id 和完整 SHA，区分失败与证据不足。"""
        ...


class DraftGateway(Protocol):
    """草稿交付边界。具体适配器需要核对仓库、来源、目标分支、候选和草稿属性。"""

    def create_draft(self, run: WorkflowRun, candidate: Candidate,
                     operation: DeliveryOperation) -> DeliveryOperation:
        """只处理已获批准且首次登记发送的操作。响应丢失时保留原 ID 并报告 UNKNOWN。"""
        ...

    def lookup(self, run: WorkflowRun, candidate: Candidate,
               operation: DeliveryOperation) -> DeliveryOperation:
        """只读核对原操作。暂时查不到不能据此重建草稿，发现不匹配要记录冲突。"""
        ...


class WorkflowRunner(Protocol):
    """单个后台 Worker 的入口。先练习执行一步，无需在线程里编写无限循环。"""

    def run_once(self, worker: str) -> bool:
        """尝试领取并处理一个步骤。没有可执行工作或竞争失败时返回 False。

        用 WorkerStore 查任务与租约，按已开放的步骤类型选择执行器或验收器，
        再用 finish 提交证据。首轮 prompt 来自标题和验收条件，修复轮追加失败
        报告与候选引用。人工审批交由 API 处理，不要让 Worker 一直占着租约等待。
        返回 True 表示本次步骤结果已提交，记录阻塞也算已提交。失租时返回 False。
        交付与核对由后续练习接入。空闲等待由 PollingWorker 负责。
        """
        ...
