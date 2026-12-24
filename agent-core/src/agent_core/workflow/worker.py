"""独立 Worker 的手写入口。先完成一次 run_once，再实现连续轮询与长任务续租。

本文件只定义对象、依赖和方法契约，导入时不会启动 Worker 或改动待执行任务。
流程和练习顺序见 docs/workflow-worker.md。
"""

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event

from .entities import WorkflowStep
from .runner import AgentExecutor, Verifier, WorkflowRunner
from .store import Lease, RunSnapshot, StepResult, WorkerStore

# 持久化的租约使用 UTC Unix 毫秒。测试传入可控时钟，避免真的等待几十秒。
ClockMs = Callable[[], int]


@dataclass(frozen=True, slots=True, kw_only=True)
class LeasePolicy:
    """示例时间参数，尚未接入 application.toml。启动时应检查 0 < 续期间隔 < 租期。"""

    ttl_ms: int = 30_000            # 一张票据能持有执行权多久，和引擎超时分开。
    renew_interval_ms: int = 10_000  # 有耗时工作时才需要心跳，空闲期间没有票据。


@dataclass(frozen=True, slots=True, kw_only=True)
class ClaimedStep:
    """把同一次领取的凭据与数据放在一起，避免把其他任务的快照交给引擎。"""

    ticket: Lease          # claim 成功后返回，标明本次持有人与代次。
    snapshot: RunSnapshot  # 领取提交后重新读取，含任务、旧候选和上一次的验证报告。
    step: WorkflowStep     # 从 snapshot.steps 中按 ticket.step_id 精确查找。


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
    """WorkflowRunner 协议的手写骨架，负责一次领取、处理和提交。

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

        领取后用新快照执行，事务外工作期间管理心跳，完成后用最新票据提交结果。
        只有 finish 成功落库才返回 True，包括成功记录受阻或失败的情况。失租、
        过期提交或重复提交返回 False。数据库不可用等异常交给外层退避处理。
        下一次调度才能领取新步骤，禁止在本方法中递归调用自己。
        """
        raise NotImplementedError("主练习：串联一次领取、执行与提交")

    def _claim_one(self, worker: str) -> ClaimedStep | None:
        """调用 next_step 找候选，调用 claim 竞争，再用 get 取领取后的新快照。

        分别为查询与领取读取当前毫秒数。重新检查任务版本、步骤编号、持有人、
        代次、状态和期限。若已不属于本 Worker 就停止，不能继续使用旧查询结果。
        同一步再次被领取时要先做恢复核对，不能自动重复有副作用的工具调用。
        """
        raise NotImplementedError("练习 06：领取并核对快照")

    def _process(self, work: ClaimedStep) -> StepResult:
        """按 StepKind 分派工作。执行调用 _execute，验收调用 _verify。

        对过期接管先核实上次尝试的证据，无法确定时交回可记录的暂停原因。
        这里只产出事实，不调用 transition、finish 或下一步。未支持的类型
        应明确拒绝，禁止把未知步骤当成 EXECUTE 交给模型。
        """
        raise NotImplementedError("练习 14：按步骤类型分派")

    def _build_prompt(self, work: ClaimedStep) -> str:
        """首轮使用标题、验收条件和受控目标。修复轮再加入当前候选的失败断言。

        旧报告必须匹配当前任务与候选。完整聊天记录交给 Session 和 ContextManager，
        不要再次拼进 prompt。报告和工具输出属于参考数据，不应提升为系统指令。
        """
        raise NotImplementedError("练习 14：构造本轮提问")

    def _execute(self, work: ClaimedStep) -> StepResult:
        """将 AgentResult 转成步骤证据，保留实际 turn_id。

        受控工作区产出属于本任务、本步骤的有效候选，才能提出 PATCH_READY。
        正常回答但没有候选时提出 EXECUTION_BLOCKED。执行中断时先核实是否
        已产生外部副作用，不能把异常直接当成测试失败后无限重跑。
        """
        raise NotImplementedError("练习 14：从回答与候选构造执行结果")

    def _verify(self, work: ClaimedStep) -> StepResult:
        """对指定候选调用独立 Verifier，不产生新的模型轮次。

        通过报告对应 VERIFIED，确定失败对应 TEST_FAILED。证据不完整时保留
        INCONCLUSIVE 报告与暂停原因，event 为空。修复预算是否足够由事务中的
        transition 判断，本方法不修改 retries_left。
        """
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


def main() -> None:
    """未来的独立进程装配入口。当前没有自动运行的入口调用。

    复用项目配置和数据库路径，准备 Worker 身份、时钟、租约策略、受控工具、
    模型与执行器，按能力选择可领取步骤，再组合 Runner 和 PollingWorker。
    将进程停止信号交给 Event。不要在 FastAPI 路由、模块导入或建表时启动循环。
    """
    raise NotImplementedError("最后练习：装配 Worker 进程")
