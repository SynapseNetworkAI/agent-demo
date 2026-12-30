"""第 13 题的公开入口。导入本包不会启动模型、创建数据库或执行评测。"""

from .dataset import EvaluationDataset
from .evaluator import Evaluator, EvidenceEvaluator
from .metrics import Metrics, MetricsCalculator
from .models import (
    Assessment, AttemptRequest, AttemptTrace, CaseResult, CheckResult, EvaluationCase,
    EvaluationRun, Evidence, Goal, ScoredAttempt, Strategy, Verdict,
)
from .report import ComparisonReport, ReportBuilder
from .runner import AttemptExecutor, EvaluationRunner, HarnessExecutor, Trial, TrialFactory

__all__ = [
    "Assessment", "AttemptExecutor", "AttemptRequest", "AttemptTrace", "CaseResult",
    "CheckResult", "ComparisonReport", "EvaluationCase", "EvaluationDataset", "EvaluationRun",
    "EvaluationRunner", "Evaluator", "Evidence", "EvidenceEvaluator", "Goal", "HarnessExecutor",
    "Metrics", "MetricsCalculator", "ReportBuilder", "ScoredAttempt", "Strategy", "Trial",
    "TrialFactory", "Verdict",
]
