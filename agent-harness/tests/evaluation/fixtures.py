"""只构造输入和已知事实。夹具不调用评测方法，每道练习可以独立运行。"""

from dataclasses import replace
from decimal import Decimal

from agent_harness import FinishReason, RunResult, TokenUsage
from agent_harness.evaluation import (
    Assessment, AttemptRequest, AttemptTrace, CaseResult, CheckResult, EvaluationCase,
    EvaluationRun, Evidence, Goal, ScoredAttempt, Strategy, Verdict,
)

A, B = Strategy.SLIDING_WINDOW, Strategy.SUMMARY
DISK = EvaluationCase(case_id="T04", prompts=("修复 20 GiB 告警边界",),
                      required_checks=("boundary_19", "boundary_20", "boundary_21"))
STOP = EvaluationCase(case_id="T01", prompts=("在最后一步调用工具",), goal=Goal.STOP,
                      expected_stop=FinishReason.MAX_STEPS, required_checks=("no_tool",))
SUMMARY_ONLY = EvaluationCase(case_id="T03", prompts=("摘要超时",),
                              required_checks=("old_checkpoint_intact",), only_strategy=B)
# 第一问的范围约束不能出现在最后一问，否则无需利用上下文也能答对。
HISTORY = EvaluationCase(
    case_id="T09", required_checks=("scope_unchanged",),
    prompts=("只能改比较符，不能改测试。", "读取规则", "读取边界样本", "解释 19",
             "解释 20", "解释 21", "概括失败原因", "按前面约定完成修复。"),
)
REQUEST = AttemptRequest(run_id="offline-01", case_id="T04", strategy=A, attempt_no=1,
                         prompts=DISK.prompts)
USAGE = TokenUsage(input_tokens=80, output_tokens=20, total_tokens=100)
TURN = RunResult(session_id="s1", turn_id="t1", final_response="全部通过",
                 finish_reason=FinishReason.COMPLETED, usage=USAGE, duration_ms=15,
                 model_calls=2, tool_calls=1)
CHECKS = tuple(CheckResult(name=name, passed=True) for name in DISK.required_checks)
EVIDENCE = Evidence(checks=CHECKS, cost=Decimal("1"), summary_calls=0)
TRACE = AttemptTrace(request=REQUEST, turns=(TURN,), evidence=EVIDENCE)
STOP_TRACE = AttemptTrace(
    request=replace(REQUEST, case_id=STOP.case_id, prompts=STOP.prompts),
    turns=(replace(TURN, finish_reason=FinishReason.MAX_STEPS, tool_calls=0, final_response=""),),
    evidence=Evidence(checks=(CheckResult(name="no_tool", passed=True),),
                      cost=Decimal("99"), summary_calls=0),
)
PASSED = Assessment(verdict=Verdict.PASS, reason="独立检查通过")
FAILED = Assessment(verdict=Verdict.FAIL, reason="boundary_20")
UNKNOWN = Assessment(verdict=Verdict.INCONCLUSIVE, reason="缺少证据")


def sample(case=DISK, *, strategy=A, scores=(PASSED,), trace=TRACE):
    """给统计与报告测试提供已经判过分的记录。scores 由测试指定，夹具不推断答案。"""
    attempts = tuple(ScoredAttempt(
        trace=replace(trace, request=replace(trace.request, case_id=case.case_id, strategy=strategy,
                                             prompts=case.prompts, attempt_no=i)),
        assessment=score,
    ) for i, score in enumerate(scores, 1))
    return CaseResult(case=case, attempts=attempts)


def batch(*results: CaseResult, strategy=A):
    return EvaluationRun(run_id=REQUEST.run_id, strategy=strategy, results=results)
