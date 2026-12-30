"""供应商可选依赖的唯一装配点。调用方提供受信配置，只加载选中的客户端。"""

from collections.abc import Callable
from pathlib import Path

from .contracts import AgentClient, PermissionMode
from .errors import SetupError


def local_client(*, profile: str, now_ms: Callable[[], int]) -> AgentClient:
    """自研模型、工具和会话配置由本地引擎加载，公共 SDK 负责桥接。"""
    try:
        from agent_harness import AgentHarness
        from .providers.local import LocalAgentClient
    except ModuleNotFoundError as exc:
        raise SetupError("请安装 agent-harness-sdk 的 local 可选依赖") from exc
    try:
        return LocalAgentClient(profile=profile, harness=AgentHarness(), now_ms=now_ms)
    except (OSError, ValueError, KeyError) as exc:
        raise SetupError(f"自研 Harness 初始化失败，请检查模型和会话配置，{type(exc).__name__}") from exc


def deepseek_client(*, profile: str, model: str, home_root: Path, workspace_root: Path,
                    request_timeout_seconds: int, permission_mode: PermissionMode) -> AgentClient:
    """此处只构造客户端。具体会话、归档和子进程在打开会话时创建。"""
    try:
        from .providers.deepseek import DeepSeekAgentClient
    except ModuleNotFoundError as exc:
        raise SetupError("请安装 agent-harness-sdk 的 deepseek 可选依赖") from exc
    return DeepSeekAgentClient(
        profile=profile, model=model, home_root=home_root, workspace_root=workspace_root,
        request_timeout_seconds=request_timeout_seconds, permission_mode=permission_mode,
    )


def codex_client(*, profile: str, model: str, home_root: Path, workspace_root: Path,
                 request_timeout_seconds: int, permission_mode: PermissionMode) -> AgentClient:
    """此处只构造客户端。具体会话、归档和子进程在打开会话时创建。"""
    try:
        from .providers.codex import CodexAgentClient
    except ModuleNotFoundError as exc:
        raise SetupError("请安装 agent-harness-sdk 的 codex 可选依赖") from exc
    return CodexAgentClient(
        profile=profile, model=model, home_root=home_root, workspace_root=workspace_root,
        request_timeout_seconds=request_timeout_seconds, permission_mode=permission_mode,
    )
