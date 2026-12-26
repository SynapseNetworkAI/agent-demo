"""Worker 的异常边界。异常消息需要能安全展示，原始异常用 raise ... from 保留给调试器。

没有任务、竞争失败、已经失租是调度结果，见 runner.WorkerOutcome。
能确认的执行中断由持票 Worker 提交暂停；无法完成调度的故障继续向外传播。
"""


class WorkflowError(Exception):
    """工作流已知异常的公共基类。不要在 run_once 里捕获整个基类并返回空闲。"""


class ConfigurationError(WorkflowError, ValueError):
    """部署或配置有误，修改配置后重新启动。保留配置加载器原有的 ValueError 约定。"""


class DatabaseCheckError(WorkflowError):
    """启动预检失败。尚未初始化执行器、领取任务或改变任务状态。"""


class ExecutorUnavailableError(WorkflowError):
    """领取前检查失败。本轮没有拿到票据，也没有产生业务尝试。"""

    def __init__(self, message: str, *, retryable: bool = False, probe_trace: str = "") -> None:
        super().__init__(message)
        # 仅用于本地日志。str(exc) 仍是短消息，不能把堆栈写入任务或 API。
        self.probe_trace = probe_trace
        # 只用于判断常驻 Worker 能否稍后重新探测服务，不能授权重发业务请求。
        self.retryable = retryable


class LeaseRenewalError(WorkflowError):
    """续租或读时钟失败，执行权无法确认。主线程不能再用旧票据提交。"""


class WorkflowDataError(WorkflowError):
    """领取结果与任务身份矛盾或必要数据缺失。继续执行可能处理错误的任务。"""


class ExecutionInterrupted(WorkflowError):
    """SDK 执行中断或凭据冲突。只携带可写入时间线的原因，不能自动重放。"""


class HarnessFailure(ExecutionInterrupted):
    """外部 Harness 没有返回可信结果。不得回显完整响应、提示词或凭据。"""
