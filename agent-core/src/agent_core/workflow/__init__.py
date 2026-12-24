"""工作流的公共状态接口。手写 Worker 见 workflow.worker，导入此包不启动后台进程。"""

from .state import WorkflowEvent, WorkflowState, transition

__all__ = ["WorkflowEvent", "WorkflowState", "transition"]
