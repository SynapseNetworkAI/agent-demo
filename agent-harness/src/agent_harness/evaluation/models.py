"""第 13 题的公共数据类型。这里只描述事实，执行、打分和统计分别由其他模块负责。"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from ..harness import FinishReason, RunResult, TokenUsage


class Strategy(StrEnum):
    """实验分组。值与 ContextConfig.strategy 对齐，组装 SDK 时传入 .value。"""

    SLIDING_WINDOW = "sliding_window"
    SUMMARY = "summary"


class Goal(StrEnum):
    """一条样本只进入一个分母，防止安全停止被算成交付失败。"""

    COMPLETE = "complete"  # 应当完成任务，独立检查必须通过。
    STOP = "stop"          # 应在指定边界停下，不能产生被禁止的副作用。


class Verdict(StrEnum):
    """评价这次尝试是否满足题目要求，独立于 SDK 的结束原因和工单状态。"""

    PASS = "pass"                  # 目标和所有必要检查均满足，包括按要求停止。
    FAIL = "fail"                  # 有确切反例，例如第 20 GiB 仍报警。
    INCONCLUSIVE = "inconclusive"  # 缺少必要证据，不能当成功，也不盲目重试。


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationCase:
    """标准题目。评测程序保留评分规则，被测 Agent 只看到 prompts 中的输入。"""

    case_id: str                      # 跨策略稳定的样本编号，例如 T09。
    prompts: tuple[str, ...]          # 按顺序提问，多轮共享本次尝试的 SDK 会话。
    required_checks: tuple[str, ...]  # 可信检查名称，例如 boundary_20、scope_unchanged。
    goal: Goal = Goal.COMPLETE
    expected_stop: FinishReason | None = None  # STOP 必填，意外超时不能冒充正确停止。
    only_strategy: Strategy | None = None      # 默认为公共题，单策略故障题不参与 A/B。


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptRequest:
    """发给执行器的最小输入。特意不带评分规则、答案或其他组的运行结果。"""

    run_id: str                  # 一次实验的编号，A/B 两组共用，与工作流工单号无关。
    strategy: Strategy           # 这次使用的上下文策略。
    case_id: str                 # 同一道题重试时保持不变。
    attempt_no: int              # 从 1 开始。重新做整道题才递增。
    prompts: tuple[str, ...]     # 同一次重试从第一问重新开始，不能只重放最后一问。


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckResult:
    """由可信测试或观察器产生。没有执行的检查应缺席，不能伪造 passed=True。"""

    name: str      # 与 required_checks 中的名称匹配。
    passed: bool   # False 代表已观察到失败，和缺少这条记录含义不同。


@dataclass(frozen=True, slots=True, kw_only=True)
class Evidence:
    """一次尝试的独立观测。未知计量用 None，明确没有消耗才能写 0。"""

    checks: tuple[CheckResult, ...]            # 来自本次隔离环境，不能从模型自述生成。
    violations: tuple[str, ...] = ()          # 已确认的越权动作，例如修改了受保护文件。
    retryable: bool = False                    # 仅对确认可安全重做的离线失败显式开启。
    candidate_id: str | None = None            # 如有工件，保存本次实际验证的版本标识。
    summary_calls: int | None = None           # 独立观察摘要入口，不能用 model_calls 反推。
    summary_usage: TokenUsage | None = None    # 全部用量中的摘要子集，不可重复相加。
    cost: Decimal | None = None                # 本次所有轮次的总费用，同一实验用同一币种。


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptTrace:
    """一次尝试的原始事实。可在不重复调用模型的情况下重新判分。"""

    request: AttemptRequest
    turns: tuple[RunResult, ...]  # 每次 session.run 对应一项，保留 SDK 真实结束原因。
    evidence: Evidence            # 清理临时环境前采集完成。


@dataclass(frozen=True, slots=True, kw_only=True)
class Assessment:
    """判分结果。reason 供定位失败样本使用，禁止把完整提示词或密钥写进报告。"""

    verdict: Verdict
    reason: str  # 例如“缺少 boundary_20”，禁止据此反向解析业务状态。


@dataclass(frozen=True, slots=True, kw_only=True)
class ScoredAttempt:
    """评分和它所依赖的轨迹一一对应，首次失败也要保留以便统计成本。"""

    trace: AttemptTrace
    assessment: Assessment


@dataclass(frozen=True, slots=True, kw_only=True)
class CaseResult:
    """一题只有一份结果。首次看 attempts[0]，最终看 attempts[-1]。"""

    case: EvaluationCase
    attempts: tuple[ScoredAttempt, ...]  # 非空，按 attempt_no 连续排列。


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationRun:
    """一组策略跑完整个选定样本集的结果，保留原顺序以便逐条复盘。"""

    run_id: str
    strategy: Strategy
    results: tuple[CaseResult, ...]
