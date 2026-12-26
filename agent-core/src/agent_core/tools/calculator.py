from typing import Protocol


def _add(**arguments: object) -> str:
    """校验参数并计算两个整数之和。"""
    if set(arguments) != {"a", "b"}:
        raise ValueError("仅接收参数 a 和 b")

    a = arguments["a"]
    b = arguments["b"]
    # 使用 type 而不是 isinstance，确保布尔值不会被当作整数接受。
    if type(a) is not int or type(b) is not int:
        raise ValueError("参数必须是整数")

    return str(a + b)


class Calculator(Protocol):
    """加法工具的可调用接口，遵循 contracts.Tool 的调用约定。"""

    def __init__(self) -> None:
        ...

    def __call__(self, **arguments: object) -> str:
        """仅接收整数 a 和 b，排除布尔值，返回和的十进制文本。"""
        return _add(**arguments)


class SimpleCalculator(Calculator):
    """简单的加法计算器实现。"""

    def __call__(self, **arguments: object) -> str:
        return _add(**arguments)


# 兼容不同的实现类命名，均指向同一个具体实现。
AddCalculator = SimpleCalculator

_calculator = SimpleCalculator()


def add(**arguments: object) -> str:
    """将简单计算器实例作为 add 工具函数暴露。"""
    return _calculator(**arguments)
