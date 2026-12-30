"""供应商只报告可证明的调用事实。业务方决定暂停、恢复或重试。"""

from dataclasses import dataclass
from enum import StrEnum

from .metering import UsageBatch


class SetupError(ValueError):
    """启动前已知的依赖或配置错误。错误消息只允许包含可公开的诊断。"""


class SessionError(RuntimeError):
    """会话创建、恢复或释放失败。不能通过新建会话自动绕过。"""


class FailureKind(StrEnum):
    REJECTED = "SDK_REJECTED"  # 有明确证据表明首次请求已被拒绝，未执行工具。
    TIMEOUT = "TIMEOUT"
    DISCONNECTED = "DISCONNECTED"
    INTERRUPTED = "INTERRUPTED"
    INVALID_RECEIPT = "INVALID_RECEIPT"


@dataclass(frozen=True, slots=True)
class Failure:
    kind: FailureKind
    message: str
    finish_reason: str | None = None


class CallError(RuntimeError):
    """已开始业务调用。即使结果未知或终态失败，也允许携带已核实的部分用量。"""

    def __init__(self, failure: Failure, *, usage: UsageBatch | None = None) -> None:
        super().__init__(failure.message)
        self.failure = failure
        self.usage = usage

    @classmethod
    def interrupted(cls, provider: str, exc: Exception, *, usage: UsageBatch | None = None) -> "CallError":
        reason = exc.__cause__ or exc
        if isinstance(reason, TimeoutError):
            kind = FailureKind.TIMEOUT
        elif isinstance(reason, OSError):
            kind = FailureKind.DISCONNECTED
        else:
            kind = FailureKind.INTERRUPTED
        return cls(Failure(kind, f"{provider} 调用中断，原因类型={type(reason).__name__}，请核对执行记录"),
                   usage=usage)

    @classmethod
    def invalid(cls, message: str, *, usage: UsageBatch | None = None) -> "CallError":
        return cls(Failure(FailureKind.INVALID_RECEIPT, message), usage=usage)
