from typing import Protocol


class Calculator(Protocol):
    """加法工具的可调用接口，遵循 contracts.Tool 的调用约定。"""

    def __call__(self, **arguments: object) -> str:
        """仅接收整数 a 和 b，排除布尔值，返回和的十进制文本。"""
        ...


class AddCalculator:
    """简单加法器，实现 Calculator 协议。"""

    def __call__(self, **arguments: object) -> str:
        """计算两个整数 a 与 b 的和，返回十进制文本；非法参数抛出 ValueError。"""
        if set(arguments) != {"a", "b"}:
            raise ValueError("加法工具仅接收整数 a 和 b")

        a = arguments["a"]
        b = arguments["b"]

        # type(...) is not int 同时排除 bool（bool 是 int 的子类）和浮点数。
        if type(a) is not int or type(b) is not int:
            raise ValueError("参数 a 和 b 必须是整数")

        return str(a + b)


def add(**arguments: object) -> str:
    """函数形式的加法工具。"""
    return AddCalculator()(**arguments)


# 常见实现类命名别名，均指向同一个加法实现。
IntegerCalculator = AddCalculator
SimpleCalculator = AddCalculator
CalculatorTool = AddCalculator
Adder = AddCalculator
calculator = AddCalculator()
