"""在 PyCharm 直接 Debug 本文件，或运行 python -m agent_workflow.workflow.worker。

按正常顺序从 SQLite 队列领取一步。需要测试数据时，启动参数 --add 会先登记一张卡。
沿 main → run_once → _claim_one → claim → state.transition 跟踪真实状态变化。
导入模块不会写入数据库。后续执行和提交仍为手写练习，见 docs/workflow-worker.md。
"""

import argparse
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from time import time_ns
from uuid import uuid4

# 使用项目虚拟环境时，按文件路径启动和用 -m 启动都能找到同一套包。
from agent_workflow.bootstrap import create_executor, create_turn_checker
from agent_workflow.config import DeepSeekProfile, get_settings
from agent_workflow.workflow.entities import StepKind, StepStatus, TaskSpec, Verdict, WorkflowStep
from agent_workflow.workflow.runner import AgentExecutor, AgentResult, ExecutionInterrupted, Verifier, WorkflowRunner
from agent_workflow.workflow.sqlite_tasks import SQLiteTaskStore
from agent_workflow.workflow.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.state import WorkflowState, WorkflowEvent
from agent_workflow.workflow.store import Lease, RunSnapshot, StepResult, WorkerStore

logger = logging.getLogger(__name__)

# Worker 以 Unix 毫秒计算租期，存储层负责转换为日期文本和毫秒尾数。测试可传入可控时钟。
ClockMs = Callable[[], int]


@dataclass(frozen=True, slots=True, kw_only=True)
class LeasePolicy:
    """示例时间参数，尚未接入 application.toml。启动时应检查 0 < 续期间隔 < 租期。"""

    ttl_ms: int = 30_000  # 一张票据能持有执行权多久，和引擎超时分开。
    renew_interval_ms: int = 10_000  # 有耗时工作时才需要心跳，空闲期间没有票据。


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedStep:
    """把同一次领取的凭据与数据放在一起，避免把其他任务的快照交给引擎。"""

    ticket: Lease  # claim 成功后返回，标明本次持有人与代次。
    snapshot: RunSnapshot  # 领取提交后重新读取，含任务、旧候选和上一次的验证报告。
    step: WorkflowStep  # 从 snapshot.steps 中按 ticket.step_id 精确查找。


@dataclass(kw_only=True)
class LeaseHeartbeat:
    """每次领取独立使用一个心跳对象，不能在多个任务之间复用运行中的线程。

    这是长任务阶段的练习。短任务可以先用固定时钟测试领取和提交。
    引擎是同步调用，若在同一线程等它返回后才续期，租约可能已经过期。
    """

    store: WorkerStore
    ticket: Lease
    policy: LeasePolicy
    now_ms: ClockMs

    def start(self) -> None:
        """开始独立续租。后续手写时在此创建本次专用的停止信号和后台线程。

        主线程在执行模型请求或验收时仍可能长时间阻塞。续租线程只能调用
        store.renew，不能替主线程执行模型、切换状态或提交结果。
        """
        raise NotImplementedError("进阶练习：启动续租心跳")

    def _renew_loop(self) -> None:
        """按间隔等待并用最新票据续租。被要求停止时应及时退出。

        更新成功后保留新截止时间。返回 None 表示失去执行权，不能重新领取
        来掩盖失效。若数据库异常导致无法确认所有权，保守地停止结果提交。
        """
        raise NotImplementedError("进阶练习：定期续租与识别失租")

    def stop(self) -> Lease | None:
        """发出停止信号，等待续租线程结束，再返回最后的有效票据或 None。

        每条退出路径都要清理心跳。即使这里取得票据，finish 仍需用最新时间
        在事务内再次校验。停止心跳本身不写任务完成状态。
        """
        raise NotImplementedError("进阶练习：停止心跳并交还最新票据")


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
        # 调用后看 result.event。此时还没有提交步骤结果，下一行 finish 才进入写事务。
        # 模型、工具和验收都在领取事务之外运行，耗时步骤还要接入心跳。
        try:
            result = self._process(work)
        except ExecutionInterrupted as exc:
            # 只收敛适配器明确标出的中断。不吞掉编程错误和手写练习中的 NotImplementedError。
            # 外部进程可能已执行过工具，先落暂停记录，不能自动重跑或切换回自研循环。
            result = StepResult(event=None, error=str(exc))

        # finish 负责在新的短事务里核验票据并保存结果。返回值表示本步是否
        # 成功提交，不能用模型是否返回文本来判断，也不能据此认定整张工单完成。
        return self.store.finish(
            work.ticket,
            now=self.now_ms(),
            result=result,
        )

    def _claim_one(self, worker: str) -> ClaimedStep | None:
        """调用 next_step 找候选，调用 claim 竞争，再用 get 取领取后的新快照。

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
        agent_result: AgentResult = self.executor.execute(work.snapshot.run, work.step, prompt=prompt)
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
                candidate=agent_result.candidate,
            )
        # 手写练习 C。候选归属不符时要保留真实轮次，但拒绝携带错误候选。
        # 在 ExecuteTests 中观察这个分支，检查下面的 candidate 是否仍被带回。
        return StepResult(
            event=WorkflowEvent.EXECUTION_BLOCKED,
            error="任务执行编号不正确",
            turn_id=agent_result.turn_id,
            candidate = agent_result.candidate,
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


def add_task(tasks: SQLiteTaskStore) -> None:
    """只准备一条测试数据，和看板一样使用 create 入队。任务编号不传给 Worker。"""
    task = tasks.create(
        TaskSpec(title="【领取调试】修复磁盘告警边界", criteria="剩余空间恰好为 20 GiB 时不告警",
                 kind="缺陷修复", priority="中", agent="Code Agent",
                 repository="agent-demo", target_branch="main"),
        submitted_by="local", request_id=str(uuid4()), now=now_ms(),
    )
    logger.info("创建成功 | run_id=%s，任务=%s，版本=%s", task.run_id, task.status, task.version)


def main(argv: list[str] | None = None) -> None:
    """运行一次正常调度。可选的 --add 只负责在调度前准备数据。"""
    parser = argparse.ArgumentParser(description="从 SQLite 队列中调度一个步骤")
    parser.add_argument("--database", type=Path, help="已执行 sql/schema.sql 的 SQLite 文件")
    parser.add_argument("--profile", help="仅领取此配置的任务，默认使用 harness.default_profile")
    parser.add_argument("--add", action="store_true", help="调度前额外提交一个测试任务")
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.database is not None:
        settings = replace(settings, database=args.database.resolve())

    # 选择配置与装配适配器只发生在入口。_process、_execute 和状态机无需判断 SDK 类型。
    profile = settings.profile(args.profile)
    executor = create_executor(settings, profile, now_ms)
    store = SQLiteWorkerStore(settings.database, profile=profile.name,
                              has_saved_turn=create_turn_checker(profile))
    if args.add:
        add_task(store)

    # 现阶段还没有常驻心跳。外部进程的租期覆盖常规启动和请求，仍以写入时的租约为准。
    policy = LeasePolicy()
    if isinstance(profile, DeepSeekProfile):
        policy = replace(policy, ttl_ms=(profile.request_timeout_seconds + 60) * 1000)
    logger.info("执行配置=%s，后端=%s", profile.name, profile.backend)
    runner = DefaultWorkflowRunner(store=store, executor=executor, now_ms=now_ms, policy=policy)
    committed = runner.run_once("worker-01")
    logger.info("本轮是否已提交步骤结果=%s", committed)


if __name__ == "__main__":
    # 仅直接运行时设置输出，让 PyCharm 按调用顺序显示调试提示。导入时不改应用日志。
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    main()
