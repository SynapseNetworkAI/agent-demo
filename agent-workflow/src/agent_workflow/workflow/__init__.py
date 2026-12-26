"""工作流的公共状态接口。启动见 worker.py，单步调度见 scheduling/runner.py。导入不会启动进程。"""

from .domain.state import WorkflowEvent, WorkflowState, transition

__all__ = ["WorkflowEvent", "WorkflowState", "transition"]
