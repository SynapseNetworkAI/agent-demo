"""Worker 和 API 的本地异常诊断。只输出调用位置与允许公开的错误信息。"""

import re
import sqlite3
import traceback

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
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and current is not stop_at and id(current) not in seen:
        seen.add(id(current))
        lines = ["Traceback (most recent call last):"]
        for frame, line in traceback.walk_tb(current.__traceback__):
            code = frame.f_code
            lines.append(f'  File "{code.co_filename}", line {line}, in {code.co_name}')
        lines.append(_description(current))
        parts.append("\n".join(lines))

        # 就绪检查会缓存一个结果。只缓存探测时生成的文本，避免长期持有请求和原始栈帧。
        if isinstance(current, ExecutorUnavailableError) and current.probe_trace:
            parts.append(current.probe_trace)
        # 优先尊重 raise ... from exc，普通嵌套异常再查 __context__。
        # 显式 from None 表示调用方有意隐藏隐式上下文。
        cause = current.__cause__
        if cause is None and not current.__suppress_context__:
            cause = current.__context__
        current = cause

    return "\n\n上层异常或处理位置\n\n".join(reversed(parts))
