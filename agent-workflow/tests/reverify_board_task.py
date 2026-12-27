"""重验测试夹具。用真实的领取、回执与完成事务构造一次受阻任务，绝不碰工作数据库。"""
import os
import sys
from pathlib import Path
from tempfile import gettempdir
from time import time_ns
from uuid import UUID, uuid4

from agent_workflow.config import get_settings
from agent_workflow.workflow.domain.entities import Candidate, CheckResult, StepKind, Verdict, VerificationReport
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal


def prepare(store: SQLiteWorkerStore, run_id: int, *, legacy: bool = False) -> None:
    """两份提交后走两条路径。新流程只重试 VERIFY，旧流程误修复且没有产生提交。"""
    now = time_ns() // 1_000_000
    journal = ExecutionJournal(store.path, profile=store.profile)

    def claim(step_id):
        ticket = store.claim(run_id, step_id, "fixture", now=now, ttl=10_000)
        assert ticket is not None
        return ticket

    def execute(number, sha=None):
        step_id = f"execute-{number}"
        ticket = claim(step_id)
        current = store.get(run_id)
        session = str(uuid4())
        call = journal.begin(current.run, current.steps[-1], session, "练习", lambda: now)
        candidate = None
        if sha:
            candidate = Candidate(run_id=run_id, step_id=step_id, source_branch=f"agent/{run_id}",
                                  candidate_sha=sha, diff_ref=f"git:{'a' * 40}..{sha}", created_at=now)
        turn = journal.complete(current.run, current.steps[-1], call, session_id=session,
                                turn_id=str(uuid4()), answer="已检查", clock=lambda: now,
                                result_ref=candidate.result_ref if candidate else None)
        result = (StepResult(event=WorkflowEvent.PATCH_READY, candidate=candidate, turn_id=turn)
                  if sha else StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, turn_id=turn,
                                         error="没有新的代码变更"))
        assert store.finish(ticket, now=now, result=result)

    execute(1, "b" * 40)
    execute(2, "c" * 40)
    error = ("unittest.loader._FailedTest.test_add" if legacy else
             "test_add · ModuleNotFoundError · 缺少模块 calculator，请检查源码目录与依赖")
    for attempt in range(1 if legacy else 3):
        if attempt:
            # 只在原步骤退避后推进虚拟时钟。所有新建步骤都在浏览器操作前入队。
            now += 30_000
        ticket = claim("verify-1")
        report = VerificationReport(
            report_id=str(uuid4()), run_id=run_id, candidate_sha="c" * 40,
            verdict=Verdict.FAIL if legacy else Verdict.INCONCLUSIVE,
            checks=(CheckResult(label=error, passed=False),), evidence_ref="internal", created_at=now,
        )
        result = StepResult(event=WorkflowEvent.TEST_FAILED if legacy else None,
                            error=None if legacy else error, report=report)
        assert store.finish(ticket, now=now, result=result)
    if legacy:
        execute(3)


if __name__ == "__main__":
    key = UUID(os.environ["BOARD_TEST_ID"])
    database, = Path(gettempdir()).glob(f"agent-board-{key}-*/board.sqlite3")
    worker = SQLiteWorkerStore(database, profile=get_settings().default_profile, supported_kinds=tuple(StepKind))
    prepare(worker, int(sys.argv[1]))
