"""Worker 和 API 的本地异常诊断。只输出调用位置与允许公开的错误信息。"""

import re
import sqlite3

from agent_harness_sdk.diagnostics import exception_trace as format_trace

from .domain.errors import ExecutorUnavailableError, WorkflowError


def _description(error: BaseException) -> str:
    """不直接格式化第三方异常。SDK 异常正文可能含请求头、响应正文和业务输入。"""
    name = type(error).__name__
    if isinstance(error, WorkflowError):
        # 项目约定 WorkflowError 只携带已脱敏的业务说明，详细原因保存在 __cause__。
        return f"{name}: {error}"
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorname", "UNKNOWN")
        # 只放行完整匹配的缺失标识符。不要把任意 SQL、约束值或触发器报错直接写入日志。
        text = str(error)
        if re.fullmatch(r"no such (?:column|table|index): [a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)?", text, re.ASCII):
            return f"{name} [{code}]: {text}"
        return f"{name} [{code}]"
    return name


def exception_trace(error: BaseException, *, stop_at: BaseException | None = None) -> str:
    """从根因到外层逐段输出真实的 Python 堆栈，适用于 except 内外及跨线程传递的异常。

    保留标准 File / line / in 格式，方便在 PyCharm 控制台跳到源码。只读取栈帧的
    文件、行号和函数名，不读取源码行、局部变量、异常附注或第三方响应。
    """
    return format_trace(
        error, stop_at=stop_at, describe=_description,
        extra=lambda exc: exc.probe_trace if isinstance(exc, ExecutorUnavailableError) else "",
    )
