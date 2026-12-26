"""兼容从仓库根目录直接运行测试时的导入。

源码仍位于 ``agent-core/src/agent_core``；这里只把包的搜索路径指向真实实现，
不复制任何业务逻辑。
"""

from pathlib import Path as _Path

__path__ = [
    str(
        _Path(__file__).resolve().parent.parent
        / "agent-core"
        / "src"
        / "agent_core"
    )
]
