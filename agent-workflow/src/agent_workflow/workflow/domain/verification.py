"""核对验收报告与候选提交，供调度和事务提交复用。"""

from .entities import AttemptStatus, StepKind, StepPurpose, StepStatus, Verdict, VerificationReport
from .state import WorkflowState
from .store import RunSnapshot


def check_report(report: VerificationReport, run_id: int, sha: str) -> bool:
    """空报告、错版本或通过结论与逐项结果矛盾时，不能授权任何远端写入。"""
    if (report.run_id != run_id or report.candidate_sha != sha or not report.report_id.strip()
            or not report.evidence_ref.strip() or any(not c.label.strip() for c in report.checks)):
        return False
    if report.verdict is Verdict.INCONCLUSIVE:
        return True
    return bool(report.checks) and (report.verdict is Verdict.PASS) == all(c.passed for c in report.checks)


def loader_failure(report: VerificationReport) -> bool:
    """旧验收器把模块无法加载记成 FAIL。仅识别全部失败项均为加载占位符的报告。"""
    failed = [item.label for item in report.checks if not item.passed]
    return report.verdict is Verdict.FAIL and bool(failed) and all(
        label.startswith("unittest.loader._FailedTest.") for label in failed
    )


def reverify_allowed(snapshot: RunSnapshot) -> bool:
    """详情按钮和写事务共用同一判断。重验只能针对已停止、未授权的原候选。

    不允许用环境重验跳过真实的业务断言，也不能把未知的执行结果当成无改动。
    业务修复预算可以为 0，重验本身不增加或消耗它。
    """
    run, candidate, report = snapshot.run, snapshot.candidate, snapshot.report
    if (run.status is not WorkflowState.BLOCKED or not snapshot.steps or not candidate or not report
            or snapshot.operation or snapshot.approval or candidate.run_id != run.run_id
            or candidate.candidate_sha != run.candidate_sha
            or not check_report(report, run.run_id, candidate.candidate_sha)
            or any(s.status in (StepStatus.PENDING, StepStatus.RUNNING) for s in snapshot.steps)):
        return False
    step = snapshot.steps[-1]
    if step.status is not StepStatus.FAILED or step.owner or step.lease_until is not None:
        return False
    if step.kind is StepKind.VERIFY:
        return report.verdict is Verdict.INCONCLUSIVE or loader_failure(report)
    # 旧流程可能在加载失败后多走了一轮修复。必须确认该轮已结束且没有新提交，
    # 保留旧 turn 与所有尝试记录，不能把它改回 PENDING。
    attempt = snapshot.failed_attempt
    return bool(loader_failure(report) and step.kind is StepKind.EXECUTE
                and step.purpose is StepPurpose.REPAIR and attempt
                and attempt.status is AttemptStatus.COMPLETED and attempt.result_ref is None
                and attempt.epoch == step.epoch and attempt.step_id == step.step_id
                and step.turn_id and attempt.turn_id == step.turn_id)
