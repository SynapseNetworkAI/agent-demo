"""为 Playwright 刚提交的任务写入执行与计量证据。只允许操作该测试进程的临时库。"""

import os
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import gettempdir
from uuid import UUID, uuid4

from agent_workflow.config import get_settings
from agent_harness_sdk.metering import CostCalculator, UsageRecorder, VersionedPriceCatalog
from agent_workflow.metering import RepricingService, SQLiteUsageStore
from agent_workflow.workflow.domain.entities import Candidate
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal
from tests.metering.fixtures import BATCH, CALL, RULE
from tests.reject_board_task import now


def prepare(path: Path, run_id: int, recorder: UsageRecorder) -> None:
    """开发已计价，写测试只有用量。通过真实的 finish 生成第二步。"""
    profile = get_settings().default_profile
    worker = SQLiteWorkerStore(path, profile=profile)
    journal = ExecutionJournal(path, profile=profile)
    ticket = worker.claim(run_id, "execute-1", "browser-test", now=now(), ttl=30_000)
    assert ticket is not None
    snapshot = worker.get(run_id)
    sdk_id = str(uuid4())
    invocation = journal.begin(snapshot.run, snapshot.steps[0], sdk_id, "开发", now)
    call = replace(CALL, input_tokens=12_345, total_tokens=12_350)
    batch = replace(BATCH, invocation_id=invocation, records=(call,))
    assert recorder.record(batch) == 1
    assert recorder.record(batch) == 0
    journal.complete(snapshot.run, snapshot.steps[0], invocation, session_id=sdk_id,
                     turn_id="turn-1", answer="已完成", clock=now)
    candidate = Candidate(run_id=run_id, step_id="execute-1", candidate_sha="a" * 40,
                          source_branch=f"agent/ag-{run_id}", diff_ref="diff-1", created_at=now())
    result = StepResult(event=WorkflowEvent.PATCH_READY, turn_id="turn-1", candidate=candidate)
    assert worker.finish(ticket, now=now(), result=result)

    assert worker.claim(run_id, "execute-2", "browser-test", now=now(), ttl=30_000)
    current = worker.get(run_id)
    second = journal.begin(current.run, current.steps[-1], str(uuid4()), "写测试", now)
    assert recorder.store.save(replace(BATCH, invocation_id=second)) == 1


if __name__ == "__main__":
    key = UUID(os.environ["BOARD_TEST_ID"])
    database, = Path(gettempdir()).glob(f"agent-board-{key}-*/board.sqlite3")
    task = int(sys.argv[1])
    usage = SQLiteUsageStore(path=database)
    priced = UsageRecorder(store=usage, calculator=CostCalculator(catalog=VersionedPriceCatalog(rules=(RULE,))))
    if sys.argv[2:] == ["--price"]:
        # 补价不会改变任务版本，也不会增加调用行数。费用区域应单独刷新。
        service = RepricingService(store=usage, calculator=priced.calculator)
        assert service.run(run_id=task, apply=True).updated == 1
    else:
        prepare(database, task, priced)
