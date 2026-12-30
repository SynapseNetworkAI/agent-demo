"""SDK 边界异常。调用方无需导入数据库或模型提供方的异常类型。"""

from .result import EngineResult


class HarnessError(RuntimeError):
    """未取得可信执行结果。由调用方判断是否需要人工核对。"""


class SessionNotFound(HarnessError):
    """要求恢复的会话不存在，禁止悄悄新建同名会话。"""


class StepLimitReached(RuntimeError):
    """让异常穿过会话上下文，跳过自动保存，再由 SDK 转成未完成的结果。"""

    def __init__(self, result: EngineResult):
        super().__init__("已达到最大模型决策次数")
        self.result = result


class DeadlineExceeded(TimeoutError):
    """只表示本地引擎的时间预算耗尽，和远端执行结果未知的网络超时分开。"""

    def __init__(self, result: EngineResult):
        super().__init__("任务超过 agent.timeout 时间预算")
        self.result = result
