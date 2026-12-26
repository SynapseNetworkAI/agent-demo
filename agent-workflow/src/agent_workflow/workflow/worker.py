"""在 PyCharm 直接 Debug 本文件，或运行 python -m agent_workflow.workflow.worker。

先从前端提交任务，由 FastAPI 写入 SQLite。Worker 只领取已有步骤，每次最多处理一步。
沿 main → initialize → run_once → _claim_one → 健康检查 → claim 跟踪真实状态变化。
导入模块不会写入数据库。执行步骤可提交候选并登记验收步骤，独立验收仍为手写练习。
"""

import argparse
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event, Thread
from time import time_ns

# 使用项目虚拟环境时，按文件路径启动和用 -m 启动都能找到同一套包。
from agent_workflow.bootstrap import create_executor
from agent_workflow.config import DeepSeekProfile, get_settings
from agent_workflow.workflow.entities import StepKind, StepStatus, Verdict, WorkflowStep
from agent_workflow.workflow.health import HealthMonitor
from agent_workflow.workflow.runner import AgentExecutor, AgentResult, ExecutionInterrupted, Verifier, WorkflowRunner
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.state import WorkflowState, WorkflowEvent
from agent_workflow.workflow.store import Lease, RunSnapshot, StepResult, WorkerStore

logger = logging.getLogger(__name__)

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
            raise ValueError("租期和续租间隔必须为整数毫秒")
        if not 0 < self.renew_interval_ms < self.ttl_ms:
            raise ValueError("续租间隔必须大于零且小于租期")


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedStep:
    """把同一次领取的凭据与数据放在一起，避免把其他任务的快照交给引擎。"""

    ticket: Lease  # claim 成功后返回，标明本次持有人与代次。
    snapshot: RunSnapshot  # 领取提交后重新读取，含任务、旧候选和上一次的验证报告。
    step: WorkflowStep  # 从 snapshot.steps 中按 ticket.step_id 精确查找。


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
    # 两种情况都要退出循环。正常停止仍可提交，失租后必须放弃提交。
    _stop_event: Event = field(init=False, repr=False)
    _thread: Thread | None = field(init=False, default=None, repr=False)
    _lost: bool = field(init=False, default=False)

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
            # join 不会把线程异常抛给主线程，必须显式记录租约已不可信。
            self._mark_lost(type(exc).__name__)

    def stop(self) -> Lease | None:
        """主线程收尾。短任务可返回原票据，长任务必须拿到最后一次续租的结果。"""
        if self._thread is None:
            return None

        # 先唤醒等待中的线程，再等正在进行的续租完成。此后票据不会再被替换。
        self._stop_event.set()
        self._thread.join()
        if self._lost:
            return None

        # 停止期间也可能过期。时钟异常时无法证明仍持有租约，也不能掩盖业务异常。
        try:
            now = self.now_ms()
        except Exception as exc:
            self._mark_lost(type(exc).__name__)
            return None
        if now >= self.ticket.lease_until:
            self._mark_lost("停止心跳时租约已过期")
            return None
        return self.ticket


@dataclass(frozen=True, kw_only=True)
class DefaultWorkflowRunner:
    """WorkflowRunner 的单步入口。先跑通领取分支，再补处理和提交。

    store 管事务与状态迁移，executor 管一次 Agent Loop，verifier 管独立验收。
    没接 verifier 时仓储只应开放 EXECUTE。审批和远端交付留给后续练习。
    """

    store: WorkerStore
    executor: AgentExecutor
    now_ms: ClockMs
    verifier: Verifier | None = None
    policy: LeasePolicy = LeasePolicy()
    health: HealthMonitor = field(default_factory=HealthMonitor)  # 每个 Worker 独立缓存，不跨配置共享。

    def run_once(self, worker: str) -> bool:
        """一次最多处理一个步骤。无候选或竞争失败立即返回 False，不在这里 sleep。

        只有 finish 成功提交结果才返回 True，包括成功记录受阻的情况。
        失租或重复提交返回 False。数据库不可用等异常交给外层退避处理。
        下一次调度才能领取新步骤，禁止在本方法中递归调用自己。
        """
        # 常驻调度时缺少执行器应该在领取前暴露，避免占着任务却无法处理。
        if self.executor is None:
            raise ValueError("执行任务需要提供 AgentExecutor")

        # 断点 2。main 传来的 worker 是进程标识。按“步入”进入 _claim_one，
        # 观察它如何把一次数据库查询变成“拿到执行权”或“本轮结束”。
        logger.info("run_once | worker=%s，尝试处理一个步骤", worker)
        work = self._claim_one(worker)
        # 队列为空和竞争失败都走这里。不应调用执行器、提交结果或在这里等待。
        if work is None:
            return False

        # 使用实际领到的步骤。它可能来自更早的提交，也可能是一条过期后重新领取的步骤。
        logger.info("领取成功 | run_id=%s，任务=%s，版本=%s，步骤=%s，状态=%s，owner=%s，epoch=%s",
                    work.ticket.run_id, work.snapshot.run.status, work.snapshot.run.version,
                    work.step.step_id, work.step.status, work.ticket.owner, work.ticket.epoch)
        # 断点 7。调用前展开 work.step.kind、work.ticket.epoch 和 work.snapshot.run。
        # 传入时钟函数，由每次续租自行取时。空队列和领取失败不会启动线程。
        heartbeat = LeaseHeartbeat(store=self.store, ticket=work.ticket,
                                   policy=self.policy, now_ms=self.now_ms)
        heartbeat.start()
        try:
            result = self._process(work)
        except ExecutionInterrupted as exc:
            # 日志练习 3。以后由适配器携带 invocation_id 和 AttemptFailure，
            # 先暂存在本轮局部变量。此处心跳仍在更新票据，不要拿 work.ticket 写失败。
            # SDK 可能已执行过工具，先请求暂停，不自动重发。其他异常继续向外传播。
            result = StepResult(event=None, error=str(exc))
        finally:
            # 无论正常完成、业务中断还是意外异常，都要收回线程。这里不能 return。
            ticket = heartbeat.stop()

        if ticket is None:
            return False
        # 日志练习 3。若收到已登记尝试的失败证据，用 ticket 调用 record_failure
        # 并直接返回。它会结束本次领取，不能继续走下面的 finish 重复提交。
        # 续租后 work.ticket 已过时。使用最后一张票据并重新取时，最终由数据库复核。
        return self.store.finish(ticket, now=self.now_ms(), result=result)

    def _claim_one(self, worker: str) -> ClaimedStep | None:
        """用 next_step 找候选，检查执行器后调用 claim 竞争，再用 get 取领取后的新快照。

        分别为查询与领取读取当前毫秒数。重新检查任务版本、步骤编号、持有人、
        代次、状态和期限。若已不属于本 Worker 就停止，不能继续使用旧查询结果。
        同一步再次被领取时要先做恢复核对，不能自动重复有副作用的工具调用。
        """
        # 在 next_step 内查看查询结果。此时只读到候选，尚未获得执行权。
        logger.info("_claim_one | next_step 查询候选")
        step = self.store.next_step(now=self.now_ms())
        if step is None:
            logger.info("_claim_one | 没有候选，跳过 claim")
            return None

        # next_step 的读事务已经结束，检查模型服务时没有占用写锁、租约或尝试次数。
        # 不健康时保留原队列，下轮再来。检查期间其他 Worker 可能已经领取同一步，
        # 所以后面必须重新取时，并由 claim 在事务内复查候选。
        if not self.health.ready(self.executor):
            return None

        # 只有拿到候选才能确定要领哪个 (run_id, step_id)。
        # 查询和领取之间可能有另一个 Worker 抢先提交，所以重新读时钟、申请租约。
        logger.info("_claim_one | claim 申请领取 run_id=%s，step_id=%s", step.run_id, step.step_id)
        ticket = self.store.claim(
            step.run_id,
            step.step_id,
            worker,
            now=self.now_ms(),
            ttl=self.policy.ttl_ms,
        )
        # 竞争失败时正常返回。数据库异常会照常抛出，不能当成竞争失败。
        if ticket is None:
            logger.info("_claim_one | 未获得租约，跳过执行和提交")
            return None

        # 断点 6。claim 的写事务已经提交。重新查询后看旧 step 和最新步骤的区别，
        # 首次领取前的对象仍为 PENDING。若是过期接管，注意观察 epoch 的变化。
        snapshot = self.store.get(ticket.run_id)
        if snapshot is None:
            return None
        current = next((item for item in snapshot.steps
                        if item.run_id == ticket.run_id and item.step_id == ticket.step_id), None)
        if (
                current is None
                or snapshot.run.run_id != ticket.run_id
                or ticket.run_id != step.run_id
                or ticket.step_id != step.step_id
                or snapshot.run.version != ticket.run_version
                or snapshot.run.status is not WorkflowState.EXECUTING
                or current.status is not StepStatus.RUNNING
                or current.owner != ticket.owner
                or ticket.owner != worker
                or current.epoch != ticket.epoch
                or current.lease_until != ticket.lease_until
                or ticket.lease_until <= self.now_ms()
        ):
            logger.info("_claim_one | 快照与租约不匹配或已过期，停止执行")
            return None
        return ClaimedStep(ticket=ticket, snapshot=snapshot, step=current)

    def _process(self, work: ClaimedStep) -> StepResult:
        """按 StepKind 分派工作。执行调用 _execute，验收调用 _verify。

        对过期接管先核实上次尝试的证据，无法确定时交回可记录的暂停原因。
        这里只产出事实，不调用 transition、finish 或下一步。未支持的类型
        应明确拒绝，禁止把未知步骤当成 EXECUTE 交给模型。
        """
        # 手写 A · 先运行 tests.workflow.process_lab.ProcessTests。
        # 1. 分派只看 work.step.kind（StepKind，定义在 entities.py）。run.kind 是看板分类，
        #    step.status 是 RUNNING，两者都不能告诉你应该执行还是验收。
        # 2. 首次执行与验收各选择一个处理方法，传入原来的 work，原样返回其 StepResult。
        #    不要在执行产生候选后顺手验收，verify-1 要等下次领取。练习用 ValueError 拒绝其他类型。
        # 3. 在调用处理方法前检查是否接管旧步骤。epoch > 1 表示这一步曾被领取，
        #    不等于修复轮。尚无恢复证据时先暂停，event 留空，error 说明待核实的原因。
        #    流程图和分阶段自测见 docs/workflow-process.md。
        snapshot: RunSnapshot = work.snapshot
        if snapshot.run.status not in (
                WorkflowState.EXECUTING,
                WorkflowState.VERIFYING,
        ):
            raise ValueError("当前任务阶段不允许执行")
        # 日志练习 5。仅对 EXECUTE 接入 latest + RecoveryManager.decide。
        # 新代次可能只需采纳旧结果，不能仅凭 epoch 或租约到期判断是否重发。
        # 尚未接入时保留下面的暂停保护，其他步骤也不能绕过各自的核验规则。
        if work.ticket.epoch > 1:
            return StepResult(
                event=None,
                error="步骤被重新领取，需要核实上次执行结果"
            )
        if work.step.status is not StepStatus.RUNNING:
            raise ValueError("该状态不可以执行", work.step.run_id, work.step.status)

        if work.step.kind == StepKind.EXECUTE:
            # 执行 _execute
            return self._execute(work)
        elif work.step.kind == StepKind.VERIFY:
            return self._verify(work)
        else:
            raise ValueError(f"不支持的步骤类型：{work.step.kind}")

    def _build_prompt(self, work: ClaimedStep) -> str:
        """首轮使用标题、验收条件和受控目标。修复轮再加入当前候选的失败断言。

        旧报告必须匹配当前任务与候选。完整聊天记录交给 Session 和 ContextManager，
        不要再次拼进 prompt。报告和工具输出属于参考数据，不应提升为系统指令。
        """
        # 首轮和修复轮共用任务描述。每个列表元素占一行，f 字符串填入当前工单的实际值。
        run = work.snapshot.run
        lines = [
            "请完成以下研发任务。",
            f"任务名称：{run.title}",
            f"目标仓库：{run.repository}",
            f"目标分支：{run.target_branch}",
            f"验收条件：{run.criteria}",
        ]

        # 首次执行通常还没有报告。修复时只参考同一任务、当前提交的失败报告。
        # 新的修复步骤有自己的 step_id，因此用 candidate_sha 匹配被验收的版本。
        report = work.snapshot.report
        if (
                report is not None
                and run.candidate_sha
                and report.run_id == run.run_id
                and report.candidate_sha == run.candidate_sha
                and report.verdict is Verdict.FAIL
        ):
            # 一份报告可能同时包含通过和失败的检查项。没有失败项时省略整个小节。
            failures = [check.label for check in report.checks if not check.passed]
            if failures:
                lines.append("上次验收未通过的检查项（仅作参考）：")
                lines.extend(f"- {label}" for label in failures)

        # join 在相邻两行之间插入换行符，返回一条可交给引擎的用户提问。
        lines.append("请分析相关代码并完成修改。")
        return "\n".join(lines)

    def _execute(self, work: ClaimedStep) -> StepResult:
        """将 AgentResult 转成步骤证据，保留实际 turn_id。

        受控工作区产出属于本任务、本步骤的有效候选，才能提出 PATCH_READY。
        正常回答但没有候选时提出 EXECUTION_BLOCKED。执行中断时先核实是否
        已产生外部副作用，不能把异常直接当成测试失败后无限重跑。
        """
        # 手写 C · 先让 _build_prompt 准备文本，再调用执行器的 execute。
        # 三个输入依次来自 work.snapshot.run、work.step 和关键字参数 prompt。
        # 执行器只调用一次。内部的多次 model.decide 由 engine.run 自己管理。
        # 检查 AgentResult.candidate 是否属于本任务、本执行步骤。只有可核实的候选
        # 才能交给验收。单凭 answer 中的“已修好”无法判断工作区里是否真的有提交。
        # 已保存的 turn_id 在无候选时也要保留，方便从看板追溯本次 Agent 对话。
        prompt = self._build_prompt(work)
        # 日志只关联任务、步骤和轮次，不打印用户输入、模型回答或密钥。
        logger.info("开始调用 Agent | run_id=%s，步骤=%s，配置=%s",
                    work.step.run_id, work.step.step_id, work.snapshot.run.harness_profile)
        agent_result: AgentResult = self.executor.execute(work.snapshot.run, work.step, prompt=prompt)
        logger.info("Agent 返回 | run_id=%s，turn_id=%s，收到候选=%s",
                    work.step.run_id, agent_result.turn_id, agent_result.candidate is not None)
        if not agent_result.candidate:
            return StepResult(
                event=WorkflowEvent.EXECUTION_BLOCKED,
                error="任务执行没有候选集",
                turn_id=agent_result.turn_id
            )
        if agent_result.candidate.run_id == work.snapshot.run.run_id and agent_result.candidate.step_id == work.step.step_id:
            # 执行成功
            return StepResult(
                event=WorkflowEvent.PATCH_READY,
                turn_id=agent_result.turn_id,
                candidate=agent_result.candidate
            )
        # 手写练习 C。候选归属不符时要保留真实轮次，但拒绝携带错误候选。
        # 在 ExecuteTests 中观察这个分支，检查下面的 candidate 是否仍被带回。
        return StepResult(
            event=WorkflowEvent.EXECUTION_BLOCKED,
            error="任务执行编号不正确",
            turn_id=agent_result.turn_id
        )

    def _verify(self, work: ClaimedStep) -> StepResult:
        """对指定候选调用独立 Verifier，不产生新的模型轮次。

        通过报告对应 VERIFIED，确定失败对应 TEST_FAILED。证据不完整时保留
        INCONCLUSIVE 报告与暂停原因，event 为空。修复预算是否足够由事务中的
        transition 判断，本方法不修改 retries_left。
        """
        # 手写 D · 先用 VerifyTests 的快照练习，当前 SQLite 队列只开放 EXECUTE。
        # 调用前检查 self.verifier 和 snapshot.candidate。候选的 step_id 指向产出它
        # 的 execute-1，当前步骤是 verify-1，二者不应要求相等。按任务和完整 SHA 核对。
        # 返回后还要确认报告属于同一任务和同一候选。无法确认时暂停，不能批准或扣次数。
        # 验收不打开 Session、不生成 turn_id，也不在这里启动下一轮修复。
        raise NotImplementedError("练习 12：把验收证据转换为工作流事件")


@dataclass(frozen=True, kw_only=True)
class PollingWorker:
    """独立进程的外层循环，负责何时再尝试，不负责如何处理一张任务卡。"""

    worker_id: str  # 本次进程的唯一标识，写入步骤的 owner，不能用 session_id 代替。
    runner: WorkflowRunner
    idle_wait_ms: int = 1_000  # 空闲轮询间隔。Event.wait 的单位为秒，调用前需换算。
    error_wait_ms: int = 5_000  # 例如数据库短暂不可用时的等待，防止连续空转并刷日志。

    def run_forever(self, stop: Event) -> None:
        """反复调用 runner.run_once(worker_id)，同一个 Worker 串行处理步骤。

        有进展时马上尝试下一步。空闲或竞争失败时可中断地等待 idle_wait_ms。
        可恢复的存储异常记录脱敏原因并退避。编程错误与未实现的方法应明确暴露。
        收到 stop 后停止新领取，允许在途步骤完成清理。不能把一次停机算成用户拒绝。
        """
        raise NotImplementedError("最后练习：可停止的数据库轮询")


def now_ms() -> int:
    return time_ns() // 1_000_000


def main(argv: list[str] | None = None) -> None:
    """从看板队列领取一步，调用配置指定的 Agent。空队列直接退出。"""
    parser = argparse.ArgumentParser(description="从前端已提交的任务中领取一个步骤并执行")
    parser.add_argument("--database", type=Path, help="已执行 sql/schema.sql 的 SQLite 文件")
    parser.add_argument("--profile", help="仅领取此配置的任务，默认使用 harness.default_profile")
    parser.add_argument("--check", action="store_true", help="只检查执行器和模型连通性，不访问工作队列")
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.database is not None:
        settings = replace(settings, database=args.database.resolve())

    # API 在入队时固定执行配置。Worker 只领取相同配置的任务，领取成功后才创建业务会话。
    profile = settings.profile(args.profile)
    executor = create_executor(settings, profile, now_ms)
    logger.info("执行配置=%s，后端=%s", profile.name, profile.backend)
    try:
        executor.initialize()
        if args.check:
            # 手动诊断绕过自动检查开关与缓存。即使工作流库尚未建表也能检查外部后端。
            result = executor.health_check()
            print(result.message)
            if not result.healthy:
                raise SystemExit(1)
            return

        store = SQLiteWorkerStore(settings.database, profile=profile.name)
        # DeepSeek 的初始租期为请求超时加 60 秒，心跳沿用同一策略定期续租。
        policy = LeasePolicy()
        if isinstance(profile, DeepSeekProfile):
            policy = replace(policy, ttl_ms=(profile.request_timeout_seconds + 60) * 1000)
        health = HealthMonitor(enabled=profile.health_check_enabled, interval=profile.health_check_interval)
        runner = DefaultWorkflowRunner(store=store, executor=executor, now_ms=now_ms, policy=policy,
                                       health=health)
        committed = runner.run_once("worker-01")
        logger.info("本轮是否已提交步骤结果=%s", committed)
    finally:
        # 空队列、初始化中断、手动检查失败和执行异常都要释放执行器持有的资源。
        executor.close()


if __name__ == "__main__":
    # 仅直接运行时设置输出，让 PyCharm 按调用顺序显示调试提示。导入时不改应用日志。
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    main()
