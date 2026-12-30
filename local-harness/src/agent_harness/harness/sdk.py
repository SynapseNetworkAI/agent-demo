"""SDK 分配会话 ID。首次创建与恢复是两个独立操作，均不接受 Workflow 的逻辑编号。"""

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from ..config import Settings, get_settings
from ..contracts import Message, Model
from ..session.sqllite import SQLiteSessionStore
from ..tools.bootstrap import create_default_registry
from ..tools.registry import ToolRegistry
from .errors import SessionNotFound
from .result import RunResult
from .session import HarnessSession


class Harness(Protocol):
    """调用方只持有句柄和执行结果，不需要组装引擎或读取消息表。"""

    def start_session(self, *, workspace: Path | None = None) -> HarnessSession:
        """首次创建。ID 由 SDK 生成，首次成功执行后才持久化。"""
        ...

    def resume_session(self, session_id: str, *, workspace: Path | None = None) -> HarnessSession:
        """只接受上次 SDK 返回的 ID。恢复失败不得自动创建替代会话。"""
        ...

    def read_turn(self, session_id: str, turn_id: str, *,
                  include_tool_text: bool = False) -> tuple[tuple[int, Message], ...]:
        """按原位置读取一轮。仅在需要展示工具参数和输出时显式请求正文。"""
        ...


@dataclass(frozen=True, kw_only=True)
class AgentHarness(AbstractContextManager["AgentHarness"]):
    """可直接使用默认配置，也可注入配置、工具和离线模型。构造时不请求模型。"""

    settings: Settings = field(default_factory=get_settings)
    registry: ToolRegistry = field(default_factory=create_default_registry)
    model: Model | None = None

    def __exit__(self, *args: object) -> None:
        # 数据库连接按每轮申请和释放，SDK 实例本身不持有长期连接。
        pass

    def require_persistence(self, *, separate_from: Path) -> None:
        """宿主要求跨进程恢复且存储相互隔离时，启动阶段通过此公开方法核对能力。"""
        config = self.settings.session
        if config.storage != "sqlite" or not config.auto_save:
            raise ValueError("跨进程恢复需要启用持久存储和自动保存")
        if config.database.resolve() == separate_from.resolve():
            raise ValueError("宿主与自研会话数据库必须分开")

    def start_session(self, *, workspace: Path | None = None) -> HarnessSession:
        return HarnessSession(_harness=self, _id=str(uuid4()), _resume=False, workspace=workspace)

    def resume_session(self, session_id: str, *, workspace: Path | None = None) -> HarnessSession:
        if not session_id or not session_id.strip():
            raise ValueError("需要上一次成功返回的 SDK 会话 ID")
        config = self.settings.session
        if config.storage != "sqlite" or not config.auto_save:
            raise SessionNotFound("当前配置不支持跨句柄恢复，请复用原句柄")
        # 按需恢复。run 在调用模型前严格加载历史，缺失时抛出 SessionNotFound。
        return HarnessSession(_harness=self, _id=session_id, _resume=True, workspace=workspace)

    def read_turn(self, session_id: str, turn_id: str, *,
                  include_tool_text: bool = False) -> tuple[tuple[int, Message], ...]:
        """只读已保存的对话，不调用模型或工具。工具正文可能含有凭据，展示前需脱敏。"""
        config = self.settings.session
        if config.storage != "sqlite" or not config.auto_save:
            raise SessionNotFound("当前配置没有可跨进程读取的会话存储")
        with SQLiteSessionStore(config.database, read_only=True) as store:
            return store.read_turn(session_id, turn_id, include_tool_text=include_tool_text)

    def run(self, prompt: str, *, workspace: Path | None = None) -> RunResult:
        """一次性提问的快捷入口。继续该对话时使用返回的 session_id 恢复。"""
        return self.start_session(workspace=workspace).run(prompt)
