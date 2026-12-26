"""在 PyCharm 直接 Debug 本文件，或运行 python -m agent_workflow.workflow.worker。

直接运行本文件且参数留空时持续轮询。通过 -m 或启动脚本运行时，默认只处理一步。
沿 main → 数据库预检 → initialize → run_once → _claim_one → 模型健康检查 → claim 跟踪状态变化。
导入模块不会写入数据库。--watch 持续领取开发、测试、验收、交付和核对步骤。
"""

import argparse
import logging
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import time_ns
from uuid import uuid4

from agent_workflow.adapters.github import GitHubDraftGateway
from agent_workflow.adapters.verification import IsolatedTests, TestVerifier
from agent_workflow.adapters.workspace import WorkspaceManager
from agent_workflow.bootstrap import create_executor
from agent_workflow.config import DeepSeekProfile, get_settings
from agent_workflow.workflow.diagnostics import exception_trace
from agent_workflow.workflow.domain.entities import StepKind
from agent_workflow.workflow.domain.errors import WorkflowError
from agent_workflow.workflow.execution.health import HealthMonitor
from agent_workflow.workflow.persistence.database_check import check_worker_database
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.scheduling.heartbeat import LeasePolicy
from agent_workflow.workflow.scheduling.polling import PollingWorker
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner

logger = logging.getLogger(__name__)


def now_ms() -> int:
    return time_ns() // 1_000_000


def main(argv: list[str] | None = None) -> None:
    """解析启动参数，选择数据库检查、模型检查、单步执行或持续轮询。"""
    if argv is None:
        # PyCharm、python -m 和安装后的 agent-worker 入口使用相同日志格式，导入时不改日志。
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
        # 直接运行文件时 __spec__ 为空，python -m 和 infra/start.sh 则有模块信息。
        # 仅无参数的文件入口默认轮询。显式参数原样交给 argparse，确保 --check-db 不会领取任务。
        if __name__ == "__main__" and __spec__ is None and len(sys.argv) == 1:
            argv = ["--watch"]
    parser = argparse.ArgumentParser(description="从前端已提交的任务中领取一个步骤并执行")
    parser.add_argument("--watch", action="store_true", help="持续处理所有步骤直到进程停止")
    parser.add_argument("--database", type=Path, help="已执行 sql/schema.sql 的 SQLite 文件")
    parser.add_argument("--profile", help="仅领取此配置的任务，默认使用 harness.default_profile")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", action="store_true", help="只检查执行器和模型连通性，不访问工作队列")
    checks.add_argument("--check-db", action="store_true", help="只检查工作流数据库，不领取任务或连接模型")
    args = parser.parse_args(argv)

    # 命令边界统一记录已知错误。仅捕获明确的运行故障，程序缺陷保留原始堆栈。
    try:
        _run_command(args)
    except (WorkflowError, sqlite3.Error) as exc:
        # SystemExit 只设置退出码，不会替我们打印 traceback。这里是已知致命故障的
        # 最终处理点。只写一条含调用链的本地日志，保留原异常供 PyCharm 查看。
        stage = "工作流数据库异常" if isinstance(exc, sqlite3.Error) else "Worker 运行失败"
        logger.error("%s\n%s", stage, exception_trace(exc))
        raise SystemExit(1) from exc


def _run_command(args: argparse.Namespace) -> None:
    """先确定实际库路径，再预检。单独检查数据库时不加载执行器或启动 SDK。"""
    settings = get_settings()
    if args.database is not None:
        settings = replace(settings, database=args.database.expanduser().resolve())

    # 数据库预检只在启动时做一次，不放进每次连接、轮询或心跳续期。
    # --check 保留原来的独立模型诊断语义，即使任务库未建好也可以使用。
    if not args.check:
        check_worker_database(settings.database)
        if args.check_db:
            print(f"工作流数据库检查通过 | {settings.database}")
            return
        logger.info("工作流数据库检查通过 | %s", settings.database)

    # API 在入队时固定执行配置。Worker 只领取相同配置的任务，领取成功后才创建业务会话。
    profile = settings.profile(args.profile)
    executor = create_executor(settings, profile, now_ms)
    logger.info("执行配置=%s，后端=%s", profile.name, profile.backend)
    try:
        executor.initialize()
        if args.check:
            # 手动诊断绕过自动检查开关与缓存。即使工作流库尚未建表也能检查外部后端。
            result = executor.health_check()
            result.raise_if_unhealthy()
            print(result.message)
            return

        store = SQLiteWorkerStore(settings.database, profile=profile.name, clock=now_ms,
                                  supported_kinds=tuple(StepKind))
        spaces = WorkspaceManager(settings.workspace_root, settings.slugs, now_ms)
        # 只读配置用于 SDK 诊断，不能在已有项目目录中写文件或发布。
        editable = not isinstance(profile, DeepSeekProfile) or profile.permission_mode == "workspace-write"
        # DeepSeek 的初始租期为请求超时加 60 秒，心跳沿用同一策略定期续租。
        policy = LeasePolicy()
        if isinstance(profile, DeepSeekProfile):
            policy = replace(policy, ttl_ms=(profile.request_timeout_seconds + 60) * 1000)
        health = HealthMonitor(enabled=profile.health_check_enabled, interval=profile.health_check_interval)
        runner = DefaultWorkflowRunner(store=store, executor=executor, now_ms=now_ms, policy=policy,
                                       health=health, workspaces=spaces if editable else None,
                                       gateway=GitHubDraftGateway(spaces),
                                       verifier=TestVerifier(spaces, IsolatedTests(settings.verification_image)))
        if args.watch:
            try:
                PollingWorker(worker_id="worker-" + uuid4().hex[:10], runner=runner).run_forever(Event())
            except KeyboardInterrupt:
                logger.info("Worker 已停止")
            return
        # 命令行未指定 --watch 时只调度一次，便于单步调试和定时任务调用。
        outcome = runner.run_once("worker-01")
        logger.info("本轮调度结果=%s", outcome.value)
    finally:
        # 空队列、初始化中断、手动检查失败和执行异常都要释放执行器持有的资源。
        executor.close()


if __name__ == "__main__":
    main()
