"""给 Playwright 刚提交的任务记录一次明确失败，不给生产 API 增加测试端点。"""

import os
import sys
from pathlib import Path
from tempfile import gettempdir
from time import time_ns
from uuid import UUID, uuid4

from agent_workflow.config import get_settings
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.turn_store import ExecutionJournal


def now() -> int:
    return time_ns() // 1_000_000


if __name__ == "__main__":
    # 不接受路径参数。没有本次服务创建的唯一临时库时直接失败。
    key = UUID(os.environ["BOARD_TEST_ID"])
    path, = Path(gettempdir()).glob(f"agent-board-{key}-*/board.sqlite3")
    run_id = int(sys.argv[1])
    profile = get_settings().default_profile
    worker = SQLiteWorkerStore(path, profile=profile)
    journal = ExecutionJournal(path, profile=profile)
    ticket = worker.claim(run_id, "execute-1", "browser-test", now=now(), ttl=30_000)
    assert ticket is not None
    if sys.argv[2:] == ["workspace"]:
        # 与 Worker 准备仓库时的失败路径相同。此时还没有调用 journal.begin。
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="Git fetch 失败（128）")
        assert worker.finish(ticket, now=now(), result=result)
        raise SystemExit(0)
    snapshot = worker.get(run_id)
    invocation = journal.begin(snapshot.run, snapshot.steps[0], str(uuid4()), "测试", now)
    rejection = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.SDK_REJECTED,
                               error_message="HTTP 400，模型 ID 不受支持")
    assert journal.record_failure(ticket, invocation, rejection, clock=now)
