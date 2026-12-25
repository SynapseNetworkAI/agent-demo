from agent_harness.tools.registry import ToolRegistry
from agent_harness.tools.system import system_info

def create_default_registry() -> ToolRegistry:

    # 创建注册中心
    registry = ToolRegistry()

    # 注册磁盘查询工具
    # 注册磁盘查询工具
    registry.register(

        # 工具唯一名称，模型通过这个名称请求调用工具
        name="get_disk_space",

        # 绑定本地 Python 函数，注意不要加括号
        tool=system_info.get_disk_space,

        # 提供给大模型的工具描述
        description="查询当前电脑的磁盘总容量、已使用容量和剩余可用空间。",

        # 工具参数的 JSON Schema
        parameters={
            "type": "object",

            # 该工具不需要输入参数
            "properties": {},

            # 没有必填参数
            "required": [],

            # 禁止传入额外参数
            "additionalProperties": False
        }
    )

    return registry