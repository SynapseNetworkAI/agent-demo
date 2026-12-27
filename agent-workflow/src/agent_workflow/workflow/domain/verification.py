"""核对验收报告与候选提交，供调度和事务提交复用。"""

from .entities import Verdict, VerificationReport


def check_report(report: VerificationReport, run_id: int, sha: str) -> bool:
    """空报告、错版本或通过结论与逐项结果矛盾时，不能授权任何远端写入。"""
    if (report.run_id != run_id or report.candidate_sha != sha or not report.report_id.strip()
            or not report.evidence_ref.strip() or any(not c.label.strip() for c in report.checks)):
        return False
    if report.verdict is Verdict.INCONCLUSIVE:
        return True
    return bool(report.checks) and (report.verdict is Verdict.PASS) == all(c.passed for c in report.checks)
