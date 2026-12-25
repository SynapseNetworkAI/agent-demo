"""进程装配入口。一名 Worker 只处理一种配置，数据库的查询与领取同步过滤该配置。"""

from collections.abc import Callable

from .config import DeepSeekProfile, Profile, WorkflowSettings
from .workflow.runner import AgentExecutor
from .workflow.turn_store import ExecutionJournal


def create_executor(settings: WorkflowSettings, profile: Profile,
                    now_ms: Callable[[], int]) -> AgentExecutor:
    """按受控类型装配。缺少依赖时在领取前报错，绝不自动切换到另一家 SDK。"""
    if isinstance(profile, DeepSeekProfile):
        try:
            from .adapters.deepseek import DeepSeekHarnessExecutor
        except ModuleNotFoundError as exc:
            raise RuntimeError("请安装 agent-workflow 的 deepseek 可选依赖") from exc
        journal = ExecutionJournal(settings.database, profile=profile.name)
        return DeepSeekHarnessExecutor(profile=profile, journal=journal, now_ms=now_ms)

    try:
        from agent_harness import AgentHarness
        from agent_harness.config import get_settings
    except ModuleNotFoundError as exc:
        raise RuntimeError("请安装 agent-workflow 的 local 可选依赖") from exc
    from .workflow.executor import EngineAgentExecutor

    # --database 只覆盖任务库。自研 SDK 用自己的配置和连接保存对话。
    local = get_settings()
    if local.session.storage != "sqlite" or not local.session.auto_save:
        raise ValueError("工作流复用本地会话需要 sqlite 存储并启用 session.auto_save")
    if local.session.database == settings.database:
        raise ValueError("工作流数据库与自研会话数据库必须分开")
    return EngineAgentExecutor(harness=AgentHarness(settings=local))


def create_turn_checker(profile: Profile) -> Callable[[str, str], bool] | None:
    """本地 SDK 通过公开接口确认落库。外部 SDK 的回执保存在工作流自己的执行日志中。"""
    if isinstance(profile, DeepSeekProfile):
        return None
    from agent_harness.session import SessionManager

    return SessionManager().has_saved_turn
