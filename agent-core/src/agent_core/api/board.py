"""看板应用服务。仅实现登记和读取，保持工作流的执行权与审批权在后端。"""

from time import time_ns

from fastapi import HTTPException

from ..workflow.entities import TaskSpec, WorkflowRun
from ..workflow.sqlite_tasks import SQLiteTaskStore, SubmissionConflict
from ..workflow.state import WorkflowState
from ..workflow.store import RunSnapshot
from .schemas import (
    CreateTask, DeliveryView, EventView, ReportView, StepView, TaskCard,
    TaskDetail, TaskPage, TaskReceipt,
)


class LocalTaskBoard:
    """本机单用户看板。注入存储实例，测试时可以安全指向独立数据库。"""

    def __init__(self, store: SQLiteTaskStore) -> None:
        self.store = store

    def submit(self, command: CreateTask, *, actor: str) -> TaskReceipt:
        # 当前仅登记本项目。目标分支只作为任务输入保存，执行时仍需独立核对权限。
        if command.repository != "agent-demo":
            raise HTTPException(403, "当前工作区只接收 agent-demo 的任务")
        spec = TaskSpec(**command.model_dump(exclude={"request_id"}))
        try:
            run = self.store.create(spec, submitted_by=actor, request_id=command.request_id,
                                    now=time_ns() // 1_000_000)
        except SubmissionConflict as exc:
            raise HTTPException(409, "相同请求编号已用于其他任务内容") from exc
        return TaskReceipt.model_validate(run, from_attributes=True)

    @staticmethod
    def _card(run: WorkflowRun) -> TaskCard:
        # 显式按响应模型投影。列表不会包含会话、审批人、验收正文和工作区路径。
        return TaskCard.model_validate(run, from_attributes=True)

    def list_tasks(self, *, actor: str, status: WorkflowState | None, q: str | None,
                   offset: int, limit: int) -> TaskPage:
        runs = self.store.list_runs(submitted_by=actor, status=status, q=q,
                                    offset=offset, limit=limit + 1)
        return TaskPage(items=[self._card(run) for run in runs[:limit]],
                        next_offset=offset + limit if len(runs) > limit else None)

    def _snapshot(self, run_id: int, actor: str) -> RunSnapshot:
        snapshot = self.store.get(run_id)
        if snapshot is None or snapshot.run.submitted_by != actor:
            raise HTTPException(404, "没有找到该任务")
        return snapshot

    def detail(self, run_id: int, *, actor: str) -> TaskDetail:
        snapshot = self._snapshot(run_id, actor)
        run = snapshot.run
        steps = [StepView.model_validate(step, from_attributes=True) for step in snapshot.steps]
        card = self._card(run)
        if steps:
            card.step = steps[-1].step_id
            card.error = steps[-1].error
        return TaskDetail(
            **card.model_dump(), session_id=run.session_id, criteria=run.criteria,
            repository=run.repository, target_branch=run.target_branch,
            retries_left=run.retries_left, steps=steps, candidate_sha=run.candidate_sha,
            source_branch=snapshot.candidate.source_branch if snapshot.candidate else None,
            report=ReportView.model_validate(snapshot.report, from_attributes=True)
            if snapshot.report else None,
            decision=snapshot.approval.decision if snapshot.approval else None,
            delivery=DeliveryView.model_validate(snapshot.operation, from_attributes=True)
            if snapshot.operation else None,
            # diff_ref 是内部引用。工作区读取和人工授权尚待手写，先不开放任何交付动作。
            diff=None, allowed_actions=[], last_seq=snapshot.last_seq,
        )

    def events(self, run_id: int, *, actor: str, after_seq: int, limit: int) -> list[EventView]:
        self._snapshot(run_id, actor)
        events = self.store.events(run_id, after_seq=after_seq, limit=limit)
        return [EventView.model_validate(event, from_attributes=True) for event in events]
