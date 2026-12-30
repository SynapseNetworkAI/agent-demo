"""按任务读取模型费用。报告只使用已经保存的用量和价格快照，不触发 SDK 调用。"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Protocol

from agent_harness_sdk.metering import Granularity, Money, UsageConflict

from ..workflow.domain.entities import StepPurpose
from .models import AttemptUsage, Coverage, PricingStatus, UsageStatus


class TaskUsageReader(Protocol):
    """报告只需读取任务的全部尝试。写入和幂等合并由 SDK 的 UsageWriter 约定。"""

    def load_task(self, run_id: int) -> tuple[AttemptUsage, ...]:
        """包括未采集用量的尝试。没有尝试时返回空元组，任务不存在时抛 KeyError。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class CostSummary:
    """任务与步骤公用的统计口径。金额只有在 COMPLETE 时才可作为全额估算。"""

    coverage: Coverage             # 完整、部分已知或未知。与任务的业务状态无关。
    attempt_count: int             # 日志中的实际尝试次数，包含没有用量和执行失败的尝试。
    complete_attempts: int         # 已核实全部用量且已计价的尝试数，含有证据的零消耗。
    usage_status: UsageStatus      # 用量采集以尝试为单位，适用于逐次明细和整轮汇总。
    collected_attempts: int        # 应有记录数已确认，且已全部收到的尝试数。
    pricing_status: PricingStatus  # 计价只以实际收到的记录为分母。
    priced_records: int            # 含已确认零元的价格快照，不能按金额是否大于零判断。
    missing_breakdown_records: int  # 未计价行中缺少输入拆分的数量，不能通过补价解决。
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

    store: TaskUsageReader

    def summarize(self, attempts: tuple[AttemptUsage, ...]) -> CostSummary:
        """每个 invocation_id 计一次，重复编号或批次归属错误抛 UsageConflict。

        尝试完整要求 expected_count 已知、条数相符且每行已定价。全部尝试完整
        才是 COMPLETE。空任务或全部缺证据为 UNKNOWN，有记录或已确认零消耗
        但其余信息不全为 PARTIAL。条数上限未知时仍保留观察到的金额和用量。
        不以执行成功与否过滤，不按今天的价格重算，不能把 @turn 当成一次模型请求。
        """
        seen = set()
        costs: Counter[str] = Counter()
        complete = collected = records = calls = unpriced = tokens = missing_split = 0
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
                if item.input_tokens is None:
                    missing_split += 1
                if item.charge is not None:
                    money = item.charge.money
                    costs[money.currency] += money.cost_amount
                    priced += 1
            unpriced += len(batch.records) - priced
            # 采集成立只要求应有条数与实际条数相符。数量未知的中断尝试即使已知
            # 明细全都定了价，也不能算作完整采集。确认零消耗则 0 == 0，正常计入。
            if batch.expected_count == len(batch.records):
                collected += 1
                if priced == len(batch.records):
                    complete += 1

        usage_status = UsageStatus.UNKNOWN
        if attempts and collected == len(attempts):
            usage_status = UsageStatus.COMPLETE
        elif records or collected:
            usage_status = UsageStatus.PARTIAL

        pricing_status = PricingStatus.UNKNOWN
        if records:
            if not unpriced:
                pricing_status = PricingStatus.PRICED
            elif unpriced == records:
                pricing_status = PricingStatus.UNPRICED
            else:
                pricing_status = PricingStatus.PARTIAL

        # 原 coverage 和 complete_attempts 继续表示金额可信范围，供原 API 调用方使用。
        coverage = Coverage.UNKNOWN
        if usage_status is UsageStatus.COMPLETE and not unpriced:
            coverage = Coverage.COMPLETE
        elif usage_status is not UsageStatus.UNKNOWN:
            coverage = Coverage.PARTIAL
        return CostSummary(
            coverage=coverage, attempt_count=len(attempts), complete_attempts=complete,
            usage_status=usage_status, collected_attempts=collected,
            pricing_status=pricing_status, priced_records=records - unpriced,
            missing_breakdown_records=missing_split,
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
