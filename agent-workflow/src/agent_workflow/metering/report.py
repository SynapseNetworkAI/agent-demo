"""按任务读取模型费用。报告只使用已经保存的用量和价格快照，不触发 SDK 调用。"""

from collections import Counter, defaultdict
from dataclasses import dataclass

from ..workflow.domain.entities import StepPurpose
from .models import AttemptUsage, Coverage, Granularity, Money, UsageConflict
from .recorder import UsageStore


@dataclass(frozen=True, slots=True, kw_only=True)
class CostSummary:
    """任务与步骤公用的统计口径。金额只有在 COMPLETE 时才可作为全额估算。"""

    coverage: Coverage             # 完整、部分已知或未知。与任务的业务状态无关。
    attempt_count: int             # 日志中的实际尝试次数，包含没有用量和执行失败的尝试。
    complete_attempts: int         # 已核实全部用量且已计价的尝试数，含有证据的零消耗。
    record_count: int              # 有效计量行数。TURN 一行可能涵盖多次模型调用。
    call_records: int              # 只有 CALL 行能够逐次核实调用，剩余行是整轮汇总。
    unpriced_records: int          # 有用量却没有价格的行数，与尚未收到的记录分开看。
    known_tokens: int              # 已知用量合计。缺少价格的记录也要统计。
    known_costs: tuple[Money, ...]  # 按币种升序排列的已定价小计，不自行换汇或补零。


@dataclass(frozen=True, slots=True, kw_only=True)
class StepCost:
    """步骤内所有尝试的合计。同为修复也可能跨多个步骤，不能仅按用途分组。"""

    step_id: str
    purpose: StepPurpose | None
    summary: CostSummary


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskCostReport:
    """一份报告只对应一个 Workflow 任务，包含该任务的各个 Agent 执行步骤。"""

    run_id: int
    summary: CostSummary       # 全任务合计，不能再次与下方小计相加。
    steps: tuple[StepCost, ...]  # 按步骤首次出现的顺序，方便与执行记录核对。


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskCostReporter:
    """把纯统计与读取分开，便于用固定输入直接验证金额和覆盖率。"""

    store: UsageStore

    def summarize(self, attempts: tuple[AttemptUsage, ...]) -> CostSummary:
        """每个 invocation_id 计一次，重复编号或批次归属错误抛 UsageConflict。

        尝试完整要求 expected_count 已知、条数相符且每行已定价。全部尝试完整
        才是 COMPLETE。空任务或全部缺证据为 UNKNOWN，有记录或已确认零消耗
        但其余信息不全为 PARTIAL。条数上限未知时仍保留观察到的金额和用量。
        不以执行成功与否过滤，不按今天的价格重算，不能把 @turn 当成一次模型请求。
        """
        seen = set()
        costs: Counter[str] = Counter()
        complete = records = calls = unpriced = tokens = 0
        for attempt in attempts:
            if attempt.invocation_id in seen:
                raise UsageConflict("报告中重复出现同一次执行尝试")
            seen.add(attempt.invocation_id)
            batch = attempt.batch
            if batch is None:
                continue
            if batch.invocation_id != attempt.invocation_id:
                raise UsageConflict("用量与执行尝试不匹配")
            batch.validate()
            records += len(batch.records)
            if batch.granularity is Granularity.CALL:
                calls += len(batch.records)
            priced = 0
            for item in batch.records:
                tokens += item.total_tokens
                if item.charge is not None:
                    money = item.charge.money
                    costs[money.currency] += money.cost_amount
                    priced += 1
            unpriced += len(batch.records) - priced
            # 期望为 0 且记录为空时也完整。期望未知时即使已收到多行也不能宣称完整。
            if batch.expected_count == len(batch.records) == priced:
                complete += 1
        coverage = Coverage.UNKNOWN
        if attempts and complete == len(attempts):
            coverage = Coverage.COMPLETE
        elif records or complete:
            coverage = Coverage.PARTIAL
        return CostSummary(
            coverage=coverage, attempt_count=len(attempts), complete_attempts=complete,
            record_count=records, call_records=calls, unpriced_records=unpriced, known_tokens=tokens,
            known_costs=tuple(Money(currency=k, cost_amount=v) for k, v in sorted(costs.items())),
        )

    def for_task(self, run_id: int) -> TaskCostReport:
        """仅读取一次任务快照，按 step_id 分组。步骤和整张任务共用 summarize。

        保留相同步骤内所有真实重试，不因接管而累加同一尝试。任务不存在时
        保留仓储的 KeyError。数据库不可用时向上传递异常，不伪造空报告。
        """
        attempts = self.store.load_task(run_id)
        steps: dict[str, list[AttemptUsage]] = defaultdict(list)
        for attempt in attempts:
            steps[attempt.step_id].append(attempt)
        return TaskCostReport(
            run_id=run_id, summary=self.summarize(attempts),
            steps=tuple(StepCost(step_id=key, purpose=group[0].purpose,
                                 summary=self.summarize(tuple(group))) for key, group in steps.items()),
        )
