"""异常堆栈仅保留调用位置和类型。应用可提供额外的安全描述与已脱敏探测记录。"""

import traceback
from collections.abc import Callable


def exception_trace(error: BaseException, *, stop_at: BaseException | None = None,
                    describe: Callable[[BaseException], str] = lambda exc: type(exc).__name__,
                    extra: Callable[[BaseException], str] = lambda exc: "") -> str:
    """不读取源码、局部变量、请求正文或第三方异常文本。处理显式因果链与循环引用。"""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and current is not stop_at and id(current) not in seen:
        seen.add(id(current))
        lines = ["Traceback (most recent call last):"]
        for frame, line in traceback.walk_tb(current.__traceback__):
            code = frame.f_code
            lines.append(f'  File "{code.co_filename}", line {line}, in {code.co_name}')
        lines.append(describe(current))
        parts.append("\n".join(lines))
        if trace := extra(current):
            parts.append(trace)
        cause = current.__cause__
        if cause is None and not current.__suppress_context__:
            cause = current.__context__
        current = cause
    return "\n\n上层异常或处理位置\n\n".join(reversed(parts))
