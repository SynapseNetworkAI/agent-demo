"""第 06 题的手写位置。复用 sqlite_tasks.py 的连接、短事务与 get，不修改看板写入。

本模块只有方法定义。每个写方法独占一次短事务，不要把耗时的引擎或测试放进来。
任务级状态在 workflow_runs，单步执行权在 workflow_steps，时间线在 workflow_outbox。
设计、字段示例和故障推演见 docs/workflow-worker.md。
"""

from pathlib import Path

from .entities import StepKind, WorkflowStep
from .sqlite_tasks import SQLiteTaskStore
from .store import Lease, StepResult


class SQLiteWorkerStore(SQLiteTaskStore):
    """按 WorkerStore 协议手写。通过普通类继承复用 SQLiteTaskStore 的现有方法。

    支持的步骤类型由启动时的装配决定。第一版只领 EXECUTE，接好独立验收器
    后再开放 VERIFY。尚未实现的交付动作不能因为排在队首就被误领。
    """

    supported_kinds: tuple[StepKind, ...]

    def __init__(self, path: Path, *,
                 supported_kinds: tuple[StepKind, ...] = (StepKind.EXECUTE,)) -> None:
        """初始化父类的数据库路径，保存本进程能处理的步骤类型。

        path 使用统一配置中的 session.database。这里不建表、不启动线程。
        后续实现应拒绝空集合以及当前执行器不支持的步骤类型。
        """
        raise NotImplementedError("练习 06：初始化 Worker 仓储")

    def next_step(self, *, now: int) -> WorkflowStep | None:
        """只读查找一个候选。没有可做的工作时返回 None，不在这里等待或休眠。

        先按 supported_kinds、任务阶段、步骤状态和同任务互斥条件过滤，再按
        创建时间与稳定的主键顺序选取。可领取的包括待执行步骤以及已到期的
        RUNNING 步骤。到期条件包含等号，now 与 lease_until 都是 UTC 毫秒。
        这里得到的只是某一时刻的快照。即使只有一个 Worker，仍要经过 claim。
        """
        raise NotImplementedError("练习 06：查找候选步骤")

    def claim(self, run_id: int, step_id: str, worker: str, *,
              now: int, ttl: int) -> Lease | None:
        """短事务 A。重新核验这一步仍可领取，竞争失败返回 None，不能调用引擎。

        使用父类的写事务。取得写锁后在同一条连接内重读任务与步骤，核对类型、
        状态、过期条件及同任务的其他租约。登记 owner、递增 epoch、设置截止时间。
        仅首次从 PENDING 领取执行步骤时向 transition 提交 CLAIMED。接管过期
        步骤、领取修复或验收步骤均不得重复提交 CLAIMED。

        同时更新任务版本并追加事件。票据中的 run_version 必须是提交后的版本。
        任一条件写入失败都要撤销整个事务。不要在写事务内调用另开连接的 get。
        """
        raise NotImplementedError("练习 06：原子领取并返回租约")

    def renew(self, ticket: Lease, *, now: int, ttl: int) -> Lease | None:
        """短事务续租，返回更新了截止时间的票据。到期或被接管后返回 None。

        核对执行中的步骤、持有人、代次、任务版本和有效期。续租只延长执行权，
        不推进任务状态，不增加 epoch 或任务版本，不消耗修复次数，也不刷屏时间线。
        在独立线程续租时，每次使用自己的数据库连接。
        """
        raise NotImplementedError("练习 06：给仍有效的租约续期")

    def finish(self, ticket: Lease, *, now: int, result: StepResult) -> bool:
        """短事务 B。只允许当前有效的执行者提交一次，迟到或重复结果返回 False。

        先重读并核对票据，再核对步骤种类、事件与证据的归属。有效事件交给
        transition 计算下一状态。候选先写入候选表，再更新任务的候选指针。
        若确实进入修复分支，才在这里扣一次修复余额。最后完成当前步骤、清空
        owner 和 lease_until、保留 epoch，并原子保存任务版本、后续步骤和事件。

        没有合法迁移的基础设施错误可用 event=None 暂停，记录 FAILED 与脱敏
        原因，不伪造状态机事件。非法证据要回滚并明确报错，不能当成正常竞争失败。
        本方法不负责保存会话，也不调用模型或其他外部服务。
        """
        raise NotImplementedError("练习 06：有条件地提交步骤结果")
