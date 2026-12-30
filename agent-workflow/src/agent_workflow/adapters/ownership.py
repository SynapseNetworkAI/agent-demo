"""应用层核对历史消息的工作区归属。公共 SDK 无需理解 run、step 和 epoch。"""

from pathlib import Path

from ..workflow.domain.entities import TurnReference


def matches_workspace(cwd: Path, root: Path, ref: TurnReference) -> bool:
    """执行完的工作树已回收，只按完整路径校验会话、步骤与租约代次。"""
    if cwd == root / ref.session_id:
        return True  # 早期只读模式没有独立工作树。
    return (cwd.name == "source" and cwd.parent.parent == root / "runs" / ref.session_id
            and cwd.parent.name.startswith(f"{ref.step_id}-e{ref.epoch}-"))
