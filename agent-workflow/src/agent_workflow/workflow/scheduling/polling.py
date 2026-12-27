"""常驻 Worker 循环。空闲和可恢复错误按策略等待，业务重试由队列决定。"""

import logging
import sqlite3
from dataclasses import dataclass
from threading import Event

from agent_workflow.workflow.diagnostics import exception_trace
from agent_workflow.workflow.domain.errors import ConfigurationError, ExecutorUnavailableError
from agent_workflow.workflow.execution.contracts import WorkerOutcome, WorkflowRunner

logger = logging.getLogger("agent_workflow.workflow.worker")


@dataclass(frozen=True, kw_only=True)
class PollingWorker:
    """独立进程的外层循环，负责何时再尝试，不负责如何处理一张任务卡。"""

    worker_id: str  # 本次进程的唯一标识，写入步骤的 owner，不能用 session_id 代替。
    runner: WorkflowRunner
    idle_wait_ms: int = 10_000  # 空闲轮询间隔。Event.wait 的单位为秒，调用前需换算。
    error_wait_ms: int = 5_000  # 例如数据库短暂不可用时的等待，防止连续空转并刷日志。

    def __post_init__(self) -> None:
        # Event.wait(0) 立即返回。错误的等待配置会让队列空闲时仍持续读库。
        if not self.worker_id.strip():
            raise ConfigurationError("常驻 Worker 必须指定非空标识")
        for value in (self.idle_wait_ms, self.error_wait_ms):
            if type(value) is not int or value <= 0:
                raise ConfigurationError("轮询等待与故障退避时间必须为正整数毫秒")

    def run_forever(self, stop: Event) -> None:
        """串行轮询。只允许重新检查服务、重新查队列，不能在这里重发一次 SDK 输入。

        运行前由宿主初始化执行器，退出后由宿主释放资源。等待用 Event.wait，停机时
        可以立即唤醒。限流和短暂网络故障可退避，配置、续租、数据或程序错误直接上抛。
        """
        while not stop.is_set():
            try:
                outcome = self.runner.run_once(self.worker_id)
            except ExecutorUnavailableError as exc:
                if not exc.retryable:
                    raise
                logger.warning("模型服务暂不可用，稍后重新探测 | worker=%s\n%s",
                               self.worker_id, exception_trace(exc))
                stop.wait(self.error_wait_ms / 1000)
                continue
            except sqlite3.OperationalError as exc:
                # 只能根据 SQLite 错误码识别锁竞争。缺表、只读、磁盘已满等必须暴露。
                code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                logger.warning("SQLite 锁竞争，稍后重新查队列 | worker=%s，错误码=%s\n%s",
                               self.worker_id, code, exception_trace(exc))
                stop.wait(self.error_wait_ms / 1000)
                continue

            # 老版本的 bool 或普通字符串在这里属于协议错误，绝不能当成有进展而无限空转。
            if not isinstance(outcome, WorkerOutcome):
                raise TypeError("WorkflowRunner.run_once 必须返回 WorkerOutcome")
            if outcome in (WorkerOutcome.IDLE, WorkerOutcome.CLAIM_CONFLICT, WorkerOutcome.LEASE_LOST):
                stop.wait(self.idle_wait_ms / 1000)
            # COMPLETED、BLOCKED、PAUSED 都已提交。本轮结束，下一轮从队列重新选取。
