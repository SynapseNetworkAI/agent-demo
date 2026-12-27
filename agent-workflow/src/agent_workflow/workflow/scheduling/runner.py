"""一次调度只领取一个步骤。协调恢复、执行、验收和交付，再持最新票据提交。"""

import logging
from dataclasses import dataclass, field, replace

from agent_workflow.adapters.workspace import WorkspaceError, WorkspaceManager
from agent_workflow.workflow.diagnostics import exception_trace
from agent_workflow.workflow.domain.entities import (
    AttemptStatus,
    DeliveryStatus,
    StepKind,
    StepPurpose,
    StepStatus,
    Verdict,
    WorkflowStep,
)
from agent_workflow.workflow.domain.errors import (
    ConfigurationError,
    ExecutionInterrupted,
    LeaseRenewalError,
    WorkflowDataError,
)
from agent_workflow.workflow.domain.recovery import RecoveryAction, RecoveryManager
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import Lease, RunSnapshot, StepResult, WorkerStore
from agent_workflow.workflow.domain.verification import check_report
from agent_workflow.workflow.execution.contracts import (
    AgentExecutor,
    AttemptInterrupted,
    DraftGateway,
    Verifier,
    WorkerOutcome,
)
from agent_workflow.workflow.execution.executor import JournaledExecutor, verified_candidate
from agent_workflow.workflow.execution.health import HealthMonitor
from agent_workflow.workflow.scheduling.heartbeat import ClockMs, LeaseHeartbeat, LeasePolicy

logger = logging.getLogger("agent_workflow.workflow.worker")


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedStep:
    """把同一次领取的凭据与数据放在一起，避免把其他任务的快照交给引擎。"""

    ticket: Lease  # claim 成功后返回，标明本次持有人与代次。
    snapshot: RunSnapshot  # 领取提交后重新读取，含任务、旧候选和上一次的验证报告。
    step: WorkflowStep  # 从 snapshot.steps 中按 ticket.step_id 精确查找。


@dataclass(frozen=True, slots=True, kw_only=True)
class RecoveredResult(StepResult):
    """候选已经只读核实，尚未提交。带回原调用和产物引用，等心跳停止后再采纳。"""

    invocation_id: str
    result_ref: str


@dataclass(frozen=True, kw_only=True)
class DefaultWorkflowRunner:
    """WorkflowRunner 的单步入口。调度结果、步骤提交与系统异常分别处理。

    store 管事务与状态迁移，executor 管一次 Agent Loop，verifier 管独立验收。
    验收通过直接交付草稿。发送资格由数据库有条件地更新，丢失回执后只读核对。
    """

    store: WorkerStore
    executor: AgentExecutor
    now_ms: ClockMs
    verifier: Verifier | None = None
    workspaces: WorkspaceManager | None = None
    gateway: DraftGateway | None = None
    policy: LeasePolicy = LeasePolicy()
    health: HealthMonitor = field(default_factory=HealthMonitor)  # 每个 Worker 独立缓存，不跨配置共享。

    def run_once(self, worker: str) -> WorkerOutcome:
        """一轮最多处理一个步骤，明确区分调度结果和基础设施异常。

        空队列或竞争失败都没有票据。拿到票据后必须先停止心跳，再用最新票据提交。
        新失败用日志事务单独提交。旧成功先采纳再 finish。两条路径都只结束一次领取。
        数据库故障、错误配置和代码缺陷向外传播，外层负责退出或退避。
        """
        if self.executor is None:
            raise ConfigurationError("执行任务需要提供 AgentExecutor")

        logger.info("run_once | worker=%s，尝试处理一个步骤", worker)
        work = self._claim_one(worker)
        # _claim_one 只有在持有有效票据时才交回 ClaimedStep。
        if isinstance(work, WorkerOutcome):
            return work

        logger.info("领取成功 | run_id=%s，步骤=%s，owner=%s，epoch=%s",
                    work.ticket.run_id, work.step.step_id, work.ticket.owner, work.ticket.epoch)
        heartbeat = LeaseHeartbeat(store=self.store, ticket=work.ticket,
                                   policy=self.policy, now_ms=self.now_ms)
        heartbeat.start()
        primary: BaseException | None = None
        result: StepResult | AttemptInterrupted
        interruption_logged = False
        try:
            result = self._process(work)
        except ExecutionInterrupted as exc:
            # 这里会把异常转换为调度结果，main 收不到这个异常。趁原始调用链还在，
            # 先记录一次，即使随后失租或停止心跳失败也能追查本次 SDK 调用。
            invocation = exc.invocation_id if isinstance(exc, AttemptInterrupted) else "不可用"
            logger.warning("执行中断 | worker=%s，run_id=%s，step_id=%s，epoch=%s，invocation_id=%s\n%s",
                           worker, work.ticket.run_id, work.ticket.step_id, work.ticket.epoch,
                           invocation, exception_trace(exc))
            interruption_logged = True
            # 已登记的失败在停止心跳后提交。没有调用编号时只保存步骤级暂停原因。
            if isinstance(exc, AttemptInterrupted):
                result = exc
            elif isinstance(exc, WorkspaceError) and work.step.kind is StepKind.EXECUTE:
                # 例如基线下载失败，或写入了受保护文件。明确阻止本步交付并记录原因。
                result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error=str(exc))
            else:
                result = StepResult(event=None, error=str(exc))
        except BaseException as exc:
            # 仅暂存并原样抛出，包括调试器中断。不能让随后 stop 的故障覆盖这条堆栈。
            primary = exc
            raise
        finally:
            try:
                ticket = heartbeat.stop()
            except Exception as cleanup:
                if primary is None:
                    raise
                # 主异常继续向上抛出。清理异常不再传播，单独记录其栈，避免覆盖主故障。
                logger.error("同时停止心跳失败 | run_id=%s，step_id=%s\n%s",
                             work.ticket.run_id, work.ticket.step_id, exception_trace(cleanup, stop_at=primary))
                detail = str(cleanup) if isinstance(cleanup, LeaseRenewalError) else type(cleanup).__name__
                primary.add_note(f"同时停止心跳失败，禁止提交。{detail}")

        if ticket is None:
            return WorkerOutcome.LEASE_LOST

        if isinstance(result, AttemptInterrupted):
            if not isinstance(self.executor, JournaledExecutor):
                raise ConfigurationError("已登记的执行中断需要使用执行器自己的日志") from result
            # 失败事务已处理步骤、工单、事件和租约。直接返回分流结果，不再 finish，
            # 也不在当前线程 sleep 或重发。到期后由下一轮按普通流程重新领取。
            outcome = self.executor.journal.record_failure_outcome(
                ticket, result.invocation_id, result.failure, clock=self.now_ms,
            )
            logger.info("中断处理结果 | run_id=%s，步骤=%s，epoch=%s，结果=%s",
                        ticket.run_id, ticket.step_id, ticket.epoch, outcome)
            return outcome

        if isinstance(result, RecoveredResult):
            # 独立核验在心跳保护下完成。adopt 只授权这一代使用旧回执，不能替代 finish。
            if not isinstance(self.executor, JournaledExecutor):
                raise ConfigurationError("采纳旧回执需要执行日志")
            if not self.executor.journal.adopt(ticket, result.invocation_id,
                                               result_ref=result.result_ref, clock=self.now_ms):
                logger.warning("旧回执采纳被拒绝 | run_id=%s，步骤=%s，epoch=%s",
                               ticket.run_id, ticket.step_id, ticket.epoch)
                return WorkerOutcome.LEASE_LOST

        # stop 或 adopt 后都可能发生接管。用最新票据和当前时间做最后一次数据库复核。
        if not self.store.finish(ticket, now=self.now_ms(), result=result):
            logger.warning("提交被拒绝 | run_id=%s，步骤=%s，epoch=%s",
                           ticket.run_id, ticket.step_id, ticket.epoch)
            return WorkerOutcome.LEASE_LOST
        if work.step.kind is not StepKind.EXECUTE:
            # 非模型步骤可在同一次事务中排队重测、用尽修复预算或停止核对。
            if result.event is WorkflowEvent.TEST_FAILED and not work.snapshot.run.retries_left:
                return WorkerOutcome.BLOCKED
            if result.event is None or (work.step.kind is StepKind.RECONCILE
                                        and result.event is WorkflowEvent.WRITE_UNCERTAIN):
                scheduled = (result.report is not None or result.event is WorkflowEvent.WRITE_UNCERTAIN)
                if scheduled and ticket.epoch < work.step.max_attempts:
                    return WorkerOutcome.RETRY_SCHEDULED
                return WorkerOutcome.BLOCKED
        if result.event is None:
            # 缺少恢复证据也会暂停，此时没有异常栈。已经记录过的 SDK 中断不重复告警。
            if not interruption_logged:
                logger.warning("步骤暂停 | run_id=%s，步骤=%s，epoch=%s，原因=%s",
                               ticket.run_id, ticket.step_id, ticket.epoch, result.error)
            return WorkerOutcome.PAUSED
        if result.event is WorkflowEvent.EXECUTION_BLOCKED:
            logger.info("步骤受阻 | run_id=%s，步骤=%s，原因=%s",
                        ticket.run_id, ticket.step_id, result.error)
            return WorkerOutcome.BLOCKED
        return WorkerOutcome.COMPLETED

    def _claim_one(self, worker: str) -> ClaimedStep | WorkerOutcome:
        """查候选 → 确认执行器可用 → 竞争领取 → 重读快照。

        没有工作、没抢到、抢到后失效三条路径都不会调用 SDK，但原因必须能区分。
        """
        logger.info("_claim_one | next_step 查询候选")
        step = self.store.next_step(now=self.now_ms())
        if step is None:
            logger.info("_claim_one | 没有候选，跳过 claim")
            return WorkerOutcome.IDLE

        # 此处读事务已结束。检查失败抛 ExecutorUnavailableError，尚未修改任务或消耗尝试。
        # 其他 Worker 可能在检查期间抢到同一步，必须让 claim 重新读取时间并复查。
        # 人工重试沿用原步骤，曾经领取过且没有自动退避时间。此时即使刚刚探测过，
        # 也要重新检查修正后的模型配置，不能凭上一次的缓存消耗新的尝试。
        manual = step.status is StepStatus.PENDING and step.epoch > 0 and step.next_retry_at is None
        if step.kind is StepKind.EXECUTE:
            self.health.ensure_ready(self.executor, force=manual)
        logger.info("_claim_one | claim 申请领取 run_id=%s，step_id=%s", step.run_id, step.step_id)
        ticket = self.store.claim(step.run_id, step.step_id, worker,
                                  now=self.now_ms(), ttl=self.policy.ttl_ms)
        if ticket is None:
            return WorkerOutcome.CLAIM_CONFLICT

        # 断点 6。claim 的写事务已提交。先核对不应改变的身份，再看可能变化的执行权。
        snapshot = self.store.get(ticket.run_id)
        if snapshot is None:
            raise WorkflowDataError(f"领取后缺少任务快照，run_id={ticket.run_id}，step_id={ticket.step_id}")
        current = self._validate_snapshot(step, ticket, snapshot, worker)
        if not self._owns_lease(snapshot, current, ticket):
            logger.warning("领取后票据已失效 | run_id=%s，步骤=%s，epoch=%s，当前代次=%s",
                           ticket.run_id, ticket.step_id, ticket.epoch, current.epoch)
            return WorkerOutcome.LEASE_LOST
        return ClaimedStep(ticket=ticket, snapshot=snapshot, step=current)

    @staticmethod
    def _validate_snapshot(step: WorkflowStep, ticket: Lease, snapshot: RunSnapshot,
                           worker: str) -> WorkflowStep:
        """验证同一次 claim 的输入、返回凭据和快照指向同一个步骤。

        数据库中的持有人会改变，但仓储发给本调用者的票据必须属于本 Worker。
        这里发现矛盾时不能伪装成正常竞争，也不能用可疑票据写 finish。
        """
        context = f"run_id={step.run_id}，step_id={step.step_id}"
        if (ticket.run_id, ticket.step_id) != (step.run_id, step.step_id):
            raise WorkflowDataError(f"领取票据与候选编号不符，{context}")
        if ticket.owner != worker:
            raise WorkflowDataError(f"领取票据持有人与申请者不符，{context}")
        if snapshot.run.run_id != ticket.run_id:
            raise WorkflowDataError(f"重读的任务编号与票据不符，{context}")
        current = next((item for item in snapshot.steps
                        if item.run_id == ticket.run_id and item.step_id == ticket.step_id), None)
        if current is None:
            raise WorkflowDataError(f"领取后快照缺少对应步骤，{context}")
        if current.kind is not step.kind:
            raise WorkflowDataError(f"领取前后步骤类型不符，{context}")
        return current

    def _owns_lease(self, snapshot: RunSnapshot, current: WorkflowStep, ticket: Lease) -> bool:
        """重读时可能已到期、被其他 Worker 接管或发生任务版本变化。旧持有人应立即停止。"""
        return (
            snapshot.run.version == ticket.run_version
            and snapshot.run.status is current.kind.running_state
            and current.status is StepStatus.RUNNING
            and current.owner == ticket.owner
            and current.epoch == ticket.epoch
            and current.lease_until == ticket.lease_until
            and ticket.lease_until > self.now_ms()
        )

    def _process(self, work: ClaimedStep) -> StepResult:
        """按 StepKind 分派工作。执行调用 _execute，验收调用 _verify。

        对过期接管先核实上次尝试的证据，无法确定时交回可记录的暂停原因。
        这里只产出事实，不调用 transition、finish 或下一步。未支持的类型
        应明确拒绝，禁止把未知步骤当成 EXECUTE 交给模型。
        """
        if work.snapshot.run.status is not work.step.kind.running_state or work.step.status is not StepStatus.RUNNING:
            raise ValueError(f"步骤 {work.step.step_id} 与当前工单阶段或租约状态不符")
        if work.step.kind in (StepKind.DELIVER, StepKind.RECONCILE):
            return self._deliver(work)

        if work.step.kind is StepKind.EXECUTE:
            # 同一执行器既负责 begin，也提供接管时的日志和产物读取器。
            # 没有登记约定的第三方执行器，不能用“没有查到日志”推断未曾发送。
            if isinstance(self.executor, JournaledExecutor):
                return self._recover_or_execute(work, self.executor)
            if work.ticket.epoch > 1:
                return StepResult(event=None, error="执行器没有提供日志，需要核实上次执行结果")
            return self._execute(work)
        if work.step.kind is StepKind.VERIFY:
            # 验收只读且按提交重建环境，失租后可以安全复测。
            return self._verify(work)
        raise ValueError(f"不支持的步骤类型：{work.step.kind}")

    def _recover_or_execute(self, work: ClaimedStep, executor: JournaledExecutor) -> StepResult:
        """先查事实再决定是否允许发送。这里不持有写锁，也不提前结束心跳。"""
        run, step = work.snapshot.run, work.step
        latest = executor.journal.latest(run.run_id, step.step_id)
        candidate = None
        if latest is not None:
            # 首次成功前工单可以尚未绑定。已有绑定则必须一致，不能跨配置或跨会话重放。
            if (latest.epoch >= work.ticket.epoch or latest.harness_profile != run.harness_profile
                    or run.external_session_id not in (None, latest.sdk_session_id)):
                return StepResult(event=None, error="上次调用的代次、执行配置或会话不匹配，需核查")

            # 仅 COMPLETED 有可能恢复。无引用时即使当前分支有提交，也不能证明由本次调用产生。
            if (latest.status is AttemptStatus.COMPLETED and latest.result_ref and latest.turn_id
                    and run.external_session_id == latest.sdk_session_id):
                reader = self.workspaces if step.purpose and self.workspaces else executor.candidates
                candidate = verified_candidate(reader, run, replace(step, epoch=latest.epoch))
                if candidate is not None and candidate.result_ref != latest.result_ref:
                    candidate = None

        action = RecoveryManager().decide(latest, max_attempts=step.max_attempts,
                                          evidence_verified=candidate is not None)
        logger.info("执行恢复决策 | run_id=%s，步骤=%s，epoch=%s，动作=%s",
                    run.run_id, step.step_id, work.ticket.epoch, action)
        if action in (RecoveryAction.EXECUTE, RecoveryAction.RETRY):
            # 前一代可能在 begin 前就退出了。只有真的准备发送时才由 begin 锁内复查并计次。
            return self._execute(work)
        if action is RecoveryAction.RESTORE:
            if latest is None or not latest.result_ref or candidate is None:
                raise WorkflowDataError("恢复决策缺少已核实的成功凭据")
            return RecoveredResult(event=WorkflowEvent.PATCH_READY, candidate=candidate, turn_id=latest.turn_id,
                                   invocation_id=latest.invocation_id, result_ref=latest.result_ref)
        if action is RecoveryAction.BLOCK:
            return StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="上次执行不可重试或次数已用尽")
        return StepResult(event=None, error="上次调用结果不确定或缺少匹配的候选提交，需要人工核实")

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
            f"任务基于提交：{run.candidate_sha or run.target_branch}",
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
        purpose = work.step.purpose
        if purpose is StepPurpose.WRITE_TESTS:
            lines.append("你是独立测试 Agent。只新增 test_*.py 文件，使用 Python unittest 覆盖每项验收条件。"
                         "禁止修改现有文件、业务实现和测试入口。新文件名严格使用 test_*.py。即使测试失败也保留真实断言。")
        elif purpose is StepPurpose.REPAIR:
            lines.append("修复未通过的业务代码，保留全部测试，不得修改测试与 CI。")
        else:
            lines.append("请分析相关代码并完成修改。业务实现和测试分开，当前只修改业务文件。")
        lines.append("直接编辑当前目录的文件，不执行 Git 操作，不提交、不推送、不创建 PR。")
        return "\n".join(lines)

    def _execute(self, work: ClaimedStep) -> StepResult:
        """将 AgentResult 转成步骤证据，保留实际 turn_id。

        受控工作区产出属于本任务、本步骤的有效候选，才能提出 PATCH_READY。
        正常回答但没有候选时提出 EXECUTION_BLOCKED。执行中断时先核实是否
        已产生外部副作用，不能把异常直接当成测试失败后无限重跑。
        """
        # 三个输入依次来自 work.snapshot.run、work.step 和关键字参数 prompt。
        # 执行器只调用一次。内部的多次 model.decide 由 engine.run 自己管理。
        # 检查 AgentResult.candidate 是否属于本任务、本执行步骤。只有可核实的候选
        # 才能交给验收。单凭 answer 中的“已修好”无法判断工作区里是否真的有提交。
        # 已保存的 turn_id 在无候选时也要保留，方便从看板追溯本次 Agent 对话。
        prompt = self._build_prompt(work)
        # 日志只关联任务、步骤和轮次，不打印用户输入、模型回答或密钥。
        logger.info("开始调用 Agent | run_id=%s，步骤=%s，配置=%s",
                    work.step.run_id, work.step.step_id, work.snapshot.run.harness_profile)
        if self.workspaces:
            if work.step.purpose is None:
                raise WorkspaceError("缺少工作区执行用途，不能确定可修改的文件范围")

            def check_before_create() -> None:
                # 等仓库锁或下载主干时可能已经失租。与发送模型输入前共用同一个只读检查，
                # 用数据库中的最新续租时间，不沿用领取时的旧截止时间。检查结束后才访问远端。
                if not isinstance(self.executor, JournaledExecutor):
                    raise WorkspaceError("执行器缺少租约核验能力，不能创建远端目标分支")
                self.executor.journal.check_before_input(work.snapshot.run, work.step, self.now_ms)

            # 每次调用创建独立副本。不可修改共享执行器，否则并发时会串用目录。
            with self.workspaces.prepare(work.snapshot.run, work.step, before_create=check_before_create) as tree:
                executor = replace(self.executor, workspace=tree, candidates=self.workspaces)
                agent_result = executor.execute(work.snapshot.run, work.step, prompt=prompt)
        else:
            agent_result = self.executor.execute(work.snapshot.run, work.step, prompt=prompt)
        logger.info("Agent 返回 | run_id=%s，turn_id=%s，收到候选=%s",
                    work.step.run_id, agent_result.turn_id, agent_result.candidate is not None)
        if not agent_result.candidate:
            return StepResult(
                event=WorkflowEvent.EXECUTION_BLOCKED,
                error="未生成可验收的代码提交，请检查工作区权限与文件改动",
                turn_id=agent_result.turn_id
            )
        if agent_result.candidate.run_id == work.snapshot.run.run_id and agent_result.candidate.step_id == work.step.step_id:
            # 执行成功
            return StepResult(
                event=WorkflowEvent.PATCH_READY,
                turn_id=agent_result.turn_id,
                candidate=agent_result.candidate
            )
        # 候选归属不符时保留真实轮次，但拒绝携带错误候选。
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
        run, candidate = work.snapshot.run, work.snapshot.candidate
        if not self.verifier or not candidate:
            return StepResult(event=None, error="缺少验收器或候选提交")
        if candidate.run_id != run.run_id or candidate.candidate_sha != run.candidate_sha:
            return StepResult(event=None, error="验收候选与工单当前版本不匹配")
        report = self.verifier.verify(run, candidate)
        if not check_report(report, run.run_id, candidate.candidate_sha):
            return StepResult(event=None, error="报告为空、版本错误或必测项未通过")
        if report.verdict is Verdict.INCONCLUSIVE:
            reason = report.checks[0].label if report.checks else "验收证据不足"
            return StepResult(event=None, report=report, error=reason)
        event = WorkflowEvent.VERIFIED if report.verdict is Verdict.PASS else WorkflowEvent.TEST_FAILED
        return StepResult(event=event, report=report)

    def _deliver(self, work: ClaimedStep) -> StepResult:
        """分支可按 SHA 核实，创建草稿的 POST 一旦登记 SENDING，就只能回读。"""
        snap = work.snapshot
        run, candidate, op = snap.run, snap.candidate, snap.operation
        sending = work.step.kind is StepKind.DELIVER
        if not (self.workspaces and self.gateway and op and candidate and snap.report
                and candidate.run_id == run.run_id == op.run_id
                and candidate.candidate_sha == run.candidate_sha == op.candidate_sha
                and snap.report.verdict is Verdict.PASS
                and check_report(snap.report, run.run_id, candidate.candidate_sha)
                and snap.approval and snap.approval.report_id == snap.report.report_id):
            return StepResult(event=None, error="缺少与当前提交匹配的交付凭据")
        if sending and op.status is DeliveryStatus.PENDING:
            # 两次检查之间的推送也可能失租。推送只能新建同一分支，不能覆盖已有内容。
            if not self.store.authorize_send(work.ticket, op.operation_id, now=self.now_ms(), claim_send=False):
                return StepResult(event=None, error="发布前交付资格已失效")
            self.workspaces.publish(run, candidate)
            if not self.store.authorize_send(work.ticket, op.operation_id, now=self.now_ms(), claim_send=True):
                return StepResult(event=None, error="创建 PR 前交付资格已失效")
            received = self.gateway.create_draft(run, candidate, op)
        else:
            # 上一代可能已在服务端成功创建草稿，即使没收到回执也不能重发。
            received = self.gateway.lookup(run, candidate, op)
        if received.status is DeliveryStatus.CONFIRMED:
            return StepResult(event=WorkflowEvent.REMOTE_CONFIRMED, operation=received)
        if received.status is DeliveryStatus.UNKNOWN:
            return StepResult(event=WorkflowEvent.WRITE_UNCERTAIN, operation=received,
                              error="未确认草稿 PR，按原操作核对")
        return StepResult(event=None, operation=received, error="PR 的仓库、分支或提交与任务不匹配")
