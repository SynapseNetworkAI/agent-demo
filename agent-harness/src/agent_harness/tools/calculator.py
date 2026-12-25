from typing import Protocol


class Calculator(Protocol):
    """加法工具的可调用接口，遵循 contracts.Tool 的调用约定。"""

    def __call__(self, **arguments: object) -> str:
        """仅接收整数 a 和 b，排除布尔值，返回和的十进制文本。"""
        ...
