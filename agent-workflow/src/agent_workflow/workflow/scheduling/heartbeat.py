"""租期策略和单步续租线程。线程只刷新票据，不领取任务或提交业务结果。"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, Thread

from agent_workflow.workflow.domain.errors import ConfigurationError, LeaseRenewalError
from agent_workflow.workflow.domain.store import Lease, WorkerStore

logger = logging.getLogger("agent_workflow.workflow.worker")


# Worker 以 Unix 毫秒计算租期，存储层负责转换为日期文本和毫秒尾数。测试可传入可控时钟。
ClockMs = Callable[[], int]


@dataclass(frozen=True, slots=True, kw_only=True)
class LeasePolicy:
    """在领取任务前校验时间参数，避免领到步骤后才发现无法启动心跳。"""

    ttl_ms: int = 30_000  # 一张票据能持有执行权多久，和引擎超时分开。
    renew_interval_ms: int = 10_000  # 有耗时工作时才需要心跳，空闲期间没有票据。

    def __post_init__(self) -> None:
        # dataclass 在构造对象时自动调用。严格检查类型，避免把 True 当成 1 毫秒。
        if type(self.ttl_ms) is not int or type(self.renew_interval_ms) is not int:
            raise ConfigurationError("租期和续租间隔必须为整数毫秒")
        if not 0 < self.renew_interval_ms < self.ttl_ms:
            raise ConfigurationError("续租间隔必须大于零且小于租期")


@dataclass(kw_only=True)
class LeaseHeartbeat:
    """第 06 题 · 在一次领取期间，由独立线程定期延长同一张租约。

    run_once 是唯一的启动者和停止者。主线程执行 _process 时，SDK 可能长时间
    没有返回。心跳线程只负责续租，每次领取都用一个新对象，空队列不创建心跳。

    测试入口见 tests/workflow/heartbeat_lab.py，双线程时序见 docs/workflow-recovery.md。
    """

    store: WorkerStore  # 与 Runner 共用仓储对象。每轮 renew 会自己打开并关闭连接。
    ticket: Lease  # 初始来自 claim。运行时只有心跳线程替换它，不能修改冻结的 Lease。
    policy: LeasePolicy  # 续期间隔和租期都用毫秒。传入 Runner 的实际配置，不能写死 30 秒。
    now_ms: ClockMs  # 可调用的时钟，每次续租前重新取值。测试可以控制时间前进。
    # 主线程先 join 再读下列字段。已知失租和无法确认租约是两种不同结果。
    _stop_event: Event = field(init=False, repr=False)
    _thread: Thread | None = field(init=False, default=None, repr=False)
    _lost: bool = field(init=False, default=False)
    _error: Exception | None = field(init=False, default=None, repr=False)

    def start(self) -> None:
        """主线程为本次领取启动一个心跳线程，然后继续执行 _process。"""
        if self._thread is not None:
            raise RuntimeError("同一次领取不能重复启动心跳")

        # 先准备停止信号，再启动线程。target 传方法本身，由子线程调用。
        self._stop_event = Event()
        self._thread = Thread(target=self._renew_loop, daemon=True)
        self._thread.start()

    def _mark_lost(self, reason: str) -> None:
        """保守地放弃提交。只记录步骤标识和原因类型，不输出 SDK 或数据库原文。"""
        self._lost = True
        logger.warning("停止续租 | run_id=%s，步骤=%s，epoch=%s，原因=%s",
                       self.ticket.run_id, self.ticket.step_id, self.ticket.epoch, reason)

    def _renew_loop(self) -> None:
        """只在心跳线程运行。每次等待结束，最多发起一次 renew。"""
        # 只有 Event.wait 使用秒。等待超时返回 False，收到停止信号则正常退出。
        interval = self.policy.renew_interval_ms / 1000
        try:
            while not self._stop_event.wait(timeout=interval):
                # 每次重新读取毫秒时钟，用上一次返回的最新票据申请续租。
                latest = self.store.renew(self.ticket, now=self.now_ms(), ttl=self.policy.ttl_ms)
                if latest is None:
                    self._mark_lost("票据已失效")
                    return

                # 即使写入期间收到了停止信号，也要保存已经提交的新截止时间。
                self.ticket = latest
        except Exception as exc:
            # Thread.join 只等待退出，不会把子线程的异常交给调用方。
            # 保留原始异常及其堆栈，等主线程 stop 时再抛出，避免在两处重复记录。
            self._error = exc

    def _renewal_error(self, phase: str, cause: Exception) -> LeaseRenewalError:
        """输出可定位的任务标识和异常类别，数据库原文仅保留在异常链中。"""
        ticket = self.ticket
        return LeaseRenewalError(
            f"{phase}失败，run_id={ticket.run_id}，step_id={ticket.step_id}，"
            f"owner={ticket.owner}，epoch={ticket.epoch}，原因类型={type(cause).__name__}"
        )

    def stop(self) -> Lease | None:
        """主线程收尾。短任务可返回原票据，长任务必须拿到最后一次续租的结果。"""
        if self._thread is None:
            return None

        # 先唤醒等待中的线程，再等正在进行的续租完成。此后票据不会再被替换。
        self._stop_event.set()
        self._thread.join()
        if self._error is not None:
            raise self._renewal_error("心跳续租", self._error) from self._error
        if self._lost:
            return None

        # 停止期间也可能过期。时钟异常时无法证明仍持有租约，也不能掩盖业务异常。
        try:
            now = self.now_ms()
        except Exception as exc:
            raise self._renewal_error("停止心跳时读取时钟", exc) from exc
        if now >= self.ticket.lease_until:
            self._mark_lost("停止心跳时租约已过期")
            return None
        return self.ticket
