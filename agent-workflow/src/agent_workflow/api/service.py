"""应用服务的接口定义。HTTP 路由以后只调用此层，后台 Worker 单独领取步骤。

actor 代表经过认证的身份，由服务端依赖提供。先检查这个身份是否能访问任务，
再查询关联的报告或消息。具体类可以在构造时注入 WorkflowStore 与会话读取器。
"""

from typing import Protocol

from ..workflow.domain.state import WorkflowState
from .schemas import (
    CreateTask, DecideTask, EventView, MessageView, ReconcileTask, RetryTask, ReverifyTask, TaskCostView,
    TaskDetail, TaskPage, TaskReceipt,
)


class TaskBoard(Protocol):
    """将看板上的动作转换成工作流命令，把领域实体转换成对用户可见的视图。"""

    def submit(self, command: CreateTask, *, actor: str) -> TaskReceipt:
        """校验仓库和角色，构造 TaskSpec 后调用 store.create，事务成功才给回执。"""
        ...

    def list_tasks(self, *, actor: str, status: WorkflowState | None, q: str | None,
                   offset: int, limit: int) -> TaskPage:
        """过滤本人可见的卡片，建议多取一条判断下一页，不加载会话内容。"""
        ...

    def detail(self, run_id: int, *, actor: str) -> TaskDetail:
        """读取 RunSnapshot，核对证据并计算当前身份在此版本可以执行的动作。"""
        ...

    def cost(self, run_id: int, *, actor: str) -> TaskCostView:
        """只读取本人任务的模型用量和估算金额，保留未计价及失败尝试。"""
        ...

    def reverify(self, run_id: int, command: ReverifyTask, *, actor: str) -> TaskReceipt:
        """核实当前报告和提交，创建新的独立验收步骤，保留已有测试和 Agent 记录。"""
        ...

    def retry(self, run_id: int, command: RetryTask, *, actor: str) -> TaskReceipt:
        """只把已核实的失败步骤重新排队，不在 API 中调用执行器。"""
        ...

    def events(self, run_id: int, *, actor: str, after_seq: int, limit: int) -> list[EventView]:
        """读取指定任务的增量时间线，只公开经过筛选的事件摘要。"""
        ...

    def messages(self, run_id: int, turn_id: str, *, actor: str) -> list[MessageView]:
        """先核实轮次属于当前用户的任务，再读该次 SDK 调用的脱敏消息。"""
        ...


class TaskService(TaskBoard, Protocol):
    """审批与手动核对接口仍待接入。"""

    def decide(self, run_id: int, command: DecideTask, *, actor: str) -> TaskReceipt:
        """从 actor 确定审批人。交给仓储做原子核对，旧版本或旧候选应返回冲突。"""
        ...

    def reconcile(self, run_id: int, command: ReconcileTask, *, actor: str) -> TaskReceipt:
        """登记一次对原交付的只读核对请求，远端查询交给后台步骤。"""
        ...
