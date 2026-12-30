"""Workflow 装配受信配置、持久化与执行器。所有供应商共享一条业务执行路径。"""

from collections.abc import Callable
from functools import partial

from agent_harness_sdk.errors import SetupError
from agent_harness_sdk.factory import codex_client, deepseek_client, local_client
from agent_harness_sdk.metering import CostCalculator, UsageRecorder
from agent_harness_sdk.registry import HarnessRegistry

from .config import Backend, LocalProfile, Profile, RemoteProfile, WorkflowSettings
from .metering import SQLiteUsageStore
from .workflow.domain.errors import ConfigurationError
from .workflow.execution.executor import HarnessExecutor
from .workflow.persistence.turn_store import ExecutionJournal


def create_executor(settings: WorkflowSettings, profile: Profile,
                    now_ms: Callable[[], int]) -> HarnessExecutor:
    """每个 Worker 只注册已选定的配置。配置不合法时在领取前报错，禁止静默降级。"""
    if isinstance(profile, RemoteProfile):
        create_client = {Backend.DEEPSEEK: deepseek_client, Backend.CODEX: codex_client}[profile.backend]
        factory = partial(create_client, profile=profile.name, model=profile.model,
                          home_root=profile.home_root, workspace_root=profile.workspace_root,
                          request_timeout_seconds=profile.request_timeout_seconds,
                          permission_mode=profile.permission_mode)
    elif isinstance(profile, LocalProfile):
        factory = partial(local_client, profile=profile.name, now_ms=now_ms)
    else:
        raise ConfigurationError("不支持的执行配置")

    registry = HarnessRegistry(text={}, agents={profile.name: factory})
    try:
        client = registry.agent(profile.name)
    except SetupError as exc:
        raise ConfigurationError(str(exc)) from exc

    # 会话和计量由 SDK 规范化；业务凭据、重试决策和费用归属由 Workflow 保存。
    journal = ExecutionJournal(settings.database, profile=profile.name)
    recorder = UsageRecorder(calculator=CostCalculator(catalog=settings.price_catalog),
                             store=SQLiteUsageStore(path=settings.database))
    return HarnessExecutor(client=client, journal=journal, now_ms=now_ms, recorder=recorder)
