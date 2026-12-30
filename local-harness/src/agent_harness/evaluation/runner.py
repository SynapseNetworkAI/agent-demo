"""离线评测的入口。每次尝试独立建环境，同一次尝试的所有问题复用会话。"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from ..harness import HarnessSession
from .dataset import EvaluationDataset
from .evaluator import Evaluator
from .models import (
    AttemptRequest, AttemptTrace, CaseResult, EvaluationCase, EvaluationRun,
    Evidence, ScoredAttempt, Strategy,
)


class AttemptExecutor(Protocol):
    """一次调用仅执行一次尝试。真实 SDK 与离线轨迹回放可以实现同一个接口。"""

    def execute(self, request: AttemptRequest) -> AttemptTrace: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Trial:
    """由外部工厂组装的单次实验资源，不向 Agent 注入隐藏评分规则。"""

    session: HarnessSession          # 本次新建的 SDK 会话，第一版使用离线模型和临时库。
    observe: Callable[[], Evidence]  # 读取本次的受控工具记录、测试断言、用量等事实。


class TrialFactory(Protocol):
    """隔离边界。测试可提供内存资源，接 SDK 时由调用方提供临时工作区和数据库。"""

    def open(self, request: AttemptRequest) -> AbstractContextManager[Trial]:
        """每次打开独立环境，退出时无论是否成功都释放资源。不得复用工作中的会话库。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class HarnessExecutor:
    """把评测输入适配为 SDK 调用。资源生命周期由注入的工厂负责。"""

    trials: TrialFactory

    def execute(self, request: AttemptRequest) -> AttemptTrace:
        """一次进入 trials.open，在同一 session 内按 prompts 顺序逐条 run。

        每轮都收集 RunResult，首个非 COMPLETED 也应保留，并停止后续提问。
        在退出作用域前调用 observe 一次，返回完整轨迹。若 SDK 或观察器抛异常，
        保留原异常并清理环境，禁止返回空轨迹伪装成结束，也不在这里重试。
        """
        raise NotImplementedError("13.3 调用 SDK 并在环境释放前采集证据")


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationRunner:
    """第三步手写。从 run 进入，经 run_case 调用执行器和判分器。"""

    executor: AttemptExecutor   # 运行输入，只生产事实。
    evaluator: Evaluator        # 对照题目打分，不执行输入。
    max_attempts: int = 1      # 含首次，仅限离线重做，不与 Worker 重试次数共享。

    def run(self, dataset: EvaluationDataset, *, run_id: str, strategy: Strategy,
            paired_only: bool = True) -> EvaluationRun:
        """一组实验的入口。先校验非空实验号、正整数次数上限和完整题集。

        使用 dataset.select 选题，按顺序逐题调用 run_case。两次 run 传相同的
        run_id 和题集、不同的 strategy。遇到系统错误向上传播，不交付半份报告。
        """
        raise NotImplementedError("13.3 编排一组样本")

    def run_case(self, case: EvaluationCase, *, run_id: str, strategy: Strategy) -> CaseResult:
        """对已校验的单题从第一次尝试开始，按顺序保存每份轨迹与判分。

        每次只给 execute 传 AttemptRequest。返回的 request 必须和本次完全相同，
        否则抛 ValueError 且不能判分。对有效轨迹调用 evaluate，保存 ScoredAttempt，
        再交给 should_retry 决定是否重新从第一问开始。工具循环由 SDK 自己负责。
        """
        raise NotImplementedError("13.3 执行一题并保留全部尝试")

    def should_retry(self, case: EvaluationCase, attempt: ScoredAttempt) -> bool:
        """只有 COMPLETE 明确 FAIL、可安全重做、无违规且尚有次数时才允许重试。

        停止类题目只试一次。禁止靠重试消除越权记录。未知结果和基础设施异常
        不进入失败重做分支。这个方法只返回决定，不改计数也不调用执行器。
        """
        raise NotImplementedError("13.3 判断这道离线题能否安全重做")
