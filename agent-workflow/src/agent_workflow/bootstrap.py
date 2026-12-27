"""进程装配入口。一名 Worker 只处理一种配置，数据库的查询与领取同步过滤该配置。"""

from collections.abc import Callable

from .config import DeepSeekProfile, Profile, WorkflowSettings
from .metering import CostCalculator, SQLiteUsageStore, UsageRecorder
from .workflow.domain.errors import ConfigurationError
from .workflow.execution.contracts import AgentExecutor
from .workflow.persistence.turn_store import ExecutionJournal


def create_executor(settings: WorkflowSettings, profile: Profile,
                    now_ms: Callable[[], int]) -> AgentExecutor:
    """按受控类型装配。缺少依赖时在领取前报错，绝不自动切换到另一家 SDK。"""
    journal = ExecutionJournal(settings.database, profile=profile.name)
    # 两种执行器共享计价与存储协议。只注入配置和路径，不持有长连接。
    recorder = UsageRecorder(calculator=CostCalculator(catalog=settings.price_catalog),
                             store=SQLiteUsageStore(path=settings.database))
    if isinstance(profile, DeepSeekProfile):
        try:
            from .adapters.deepseek import DeepSeekHarnessExecutor
        except ModuleNotFoundError as exc:
            raise ConfigurationError("请安装 agent-workflow 的 deepseek 可选依赖") from exc
        return DeepSeekHarnessExecutor(profile=profile, journal=journal, now_ms=now_ms, recorder=recorder)

    try:
        from agent_harness import AgentHarness
    except ModuleNotFoundError as exc:
        raise ConfigurationError("请安装 agent-workflow 的 local 可选依赖") from exc
    from .workflow.execution.executor import EngineAgentExecutor

    # 工厂只负责装配。执行器的统一 initialize 入口负责检查 SDK 持久化与隔离要求。
    try:
        harness = AgentHarness()
    except (OSError, ValueError, KeyError) as exc:
        raise ConfigurationError(f"自研 Harness 初始化失败，请检查模型和会话配置，{type(exc).__name__}") from exc
    return EngineAgentExecutor(harness=harness, journal=journal, now_ms=now_ms, recorder=recorder)
