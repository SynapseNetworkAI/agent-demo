from collections.abc import Mapping
from dataclasses import dataclass

from agent_harness.contracts import Tool

@dataclass(frozen=True)
class ToolDefinition:
    """保存一个工具的完整定义。"""

    # 工具唯一名称
    name: str

    # 本地实际执行的函数
    tool: Tool

    # 提供给大模型的工具功能描述
    description: str

    # 提供给大模型的参数 JSON Schema
    parameters: Mapping[str, object]

class ToolRegistry:

    def __init__(self):

        # 创建一个空字典，用于保存所有工具
        # Key：工具名称
        # Value：工具定义对象
        self._tools: dict[str, ToolDefinition] = {}

    """管理允许模型调用的本地工具及其参数描述。"""

    def register(self, name: str, tool: Tool, *, description: str,
                 parameters: Mapping[str, object]) -> None:
        """按唯一名称注册函数和参数 JSON Schema，重复名称应报错。"""
        # 1. 检查工具名称是否为空
        if not name.strip():
            raise ValueError("工具名称不能为空")

        # 2. 检查工具是否已经注册
        if name in self._tools:
            raise ValueError(f"工具 {name} 已经注册，不能重复注册")

        # 3. 检查传入的工具是否可以调用
        if not callable(tool):
            raise TypeError(f"工具 {name} 必须是可调用对象")
        self._tools[name] = ToolDefinition(name, tool, description, parameters)

    def tools(self) -> Mapping[str, Tool]:
        """提供给 run 的工具映射，键是模型返回的工具名。"""
        return {
            name: definition.tool
            for name, definition in self._tools.items()
        }

    def schemas(self) -> tuple[Mapping[str, object], ...]:
        """提供给模型适配器的工具描述，只包含可序列化的数据。"""
        """将注册的工具转换成大模型能够识别的 JSON Schema。"""

        # 保存所有工具描述
        schemas = []

        # 遍历已经注册的工具
        for definition in self._tools.values():
            schema = {
                "type": "function",
                "function": {
                    "name": definition.name,
                    "description": definition.description,
                    "parameters": dict(definition.parameters)
                }
            }

            # 将工具描述加入列表
            schemas.append(schema)

        # 返回元组
        return tuple(schemas)

if __name__ == "__main__":

    # 定义一个简单的加法工具
    def add(**arguments: object) -> str:

        a = arguments["a"]
        b = arguments["b"]

        if type(a) is not int or type(b) is not int:
            raise ValueError("参数必须是整数")

        return str(a + b)

    # 创建工具注册中心
    registry = ToolRegistry()

    # 注册加法工具
    registry.register(
        name="add",

        # 注意这里传递的是函数本身，不加括号
        tool=add,

        description="计算两个整数之和",

        parameters={
            "type": "object",
            "properties": {
                "a": {
                    "type": "integer",
                    "description": "第一个整数"
                },
                "b": {
                    "type": "integer",
                    "description": "第二个整数"
                }
            },
            "required": ["a", "b"]
        }
    )

    # 查看注册结果，仅用于当前调试
    print(registry.tools())
    print(registry.schemas())