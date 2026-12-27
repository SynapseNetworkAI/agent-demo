"""看板应用服务。提交和重试均只入队，执行权始终由 Worker 领取。"""

import logging
import re
from collections.abc import Callable
from pathlib import Path
from time import time_ns

from fastapi import HTTPException

from ..adapters.messages import TranscriptUnavailable, VisibleMessage
from ..adapters.verification import loader_diagnosis
from ..adapters.workspace import WorkspaceError, WorkspaceManager
from ..metering import SQLiteUsageStore, TaskCostReporter
from ..workflow.diagnostics import exception_trace
from ..workflow.domain.entities import TaskSpec, TurnReference, VerificationReport, WorkflowRun, WorkflowStep
from ..workflow.domain.verification import loader_failure, reverify_allowed
from ..workflow.domain.repository import Repository
from ..workflow.domain.recovery import RetryEvidence, manual_retry_allowed
from ..workflow.persistence.sqlite_tasks import RetryConflict, SQLiteTaskStore, SubmissionConflict
from ..workflow.domain.state import WorkflowState
from ..workflow.domain.store import RunSnapshot
from .schemas import (
    Action, CreateTask, DeliveryView, EventView, MessageView, ReportView, RetryTask, ReverifyTask, StepView, TaskCard,
    TaskCostView, TaskDetail, TaskPage, TaskReceipt,
)


logger = logging.getLogger(__name__)


class LocalTaskBoard:
    """本机单用户看板。注入存储实例，测试时可以安全指向独立数据库。"""

    def __init__(self, store: SQLiteTaskStore, *, repositories: tuple[str, ...] = (),
                 workspace_root: Path | None = None,
                 read_turn: Callable[[TurnReference], list[VisibleMessage]] | None = None,
                 verify_paused: Callable[[RunSnapshot], RetryEvidence | None] = lambda _: None) -> None:
        self.store = store
        self.workspace_root = workspace_root
        self.read_turn = read_turn
        self.repositories = repositories
        self.verify_paused = verify_paused

    def submit(self, command: CreateTask, *, actor: str) -> TaskReceipt:
        # 前端不能把本地目录、凭据或任意网络地址交给拥有推送权限的进程。
        if Repository.parse(command.repository).slug not in self.repositories:
            raise HTTPException(403, "该仓库尚未登记到 workflow.repositories")
        spec = TaskSpec(**command.model_dump(exclude={"request_id"}))
        try:
            run = self.store.create(spec, submitted_by=actor, request_id=command.request_id,
                                    now=time_ns() // 1_000_000)
        except SubmissionConflict as exc:
            raise HTTPException(409, "相同请求编号已用于其他任务内容") from exc
        return TaskReceipt.model_validate(run, from_attributes=True)

    @staticmethod
    def _card(run: WorkflowRun, step: WorkflowStep | None) -> TaskCard:
        # 显式按响应模型投影。列表不会包含会话、审批人、验收正文和工作区路径。
        card = TaskCard.model_validate(run, from_attributes=True)
        if step:
            card.step_purpose = step.purpose
            card.step, card.step_status, card.error = step.step_id, step.status, step.error
        return card

    def list_tasks(self, *, actor: str, status: WorkflowState | None, q: str | None,
                   offset: int, limit: int) -> TaskPage:
        runs = self.store.list_cards(submitted_by=actor, status=status, q=q,
                                     offset=offset, limit=limit + 1)
        return TaskPage(items=[self._card(run, step) for run, step in runs[:limit]],
                        next_offset=offset + limit if len(runs) > limit else None)

    def _snapshot(self, run_id: int, actor: str) -> RunSnapshot:
        snapshot = self.store.get(run_id)
        if snapshot is None or snapshot.run.submitted_by != actor:
            raise HTTPException(404, "没有找到该任务")
        return snapshot

    def _base_sha(self, snapshot: RunSnapshot) -> str | None:
        """优先读已落库的 git:基线..候选。没有候选时只读本地固定引用，绝不 fetch。"""
        candidate = snapshot.candidate
        if candidate:
            match = re.fullmatch(r"git:([0-9a-f]{40}|[0-9a-f]{64})\.\." + re.escape(candidate.candidate_sha),
                                 candidate.diff_ref)
            if match:
                return match[1]
        if self.workspace_root and any(s.epoch for s in snapshot.steps):
            spaces = WorkspaceManager(self.workspace_root, self.repositories, lambda: time_ns() // 1_000_000)
            try:
                if spaces.cache(snapshot.run).is_dir():
                    return spaces.base(snapshot.run)
            except (WorkspaceError, ValueError):
                # 工作树准备中、旧缓存丢失都可能还没有基线，不用远程分支的新值代替。
                logger.debug("任务基线暂不可读 | run_id=%s", snapshot.run.run_id)
        return None

    def _report_view(self, report: VerificationReport) -> ReportView:
        view = ReportView.model_validate(report, from_attributes=True)
        if loader_failure(report):
            view.diagnosis = loader_diagnosis(self.workspace_root, report)
        return view

    def detail(self, run_id: int, *, actor: str) -> TaskDetail:
        snapshot = self._snapshot(run_id, actor)
        run = snapshot.run
        steps = [StepView.model_validate(step, from_attributes=True) for step in snapshot.steps]
        card = self._card(run, snapshot.steps[-1] if steps else None)
        evidence = self.verify_paused(snapshot)
        if evidence and steps:
            # GET 只展示补充核实的结果，不改变历史数据。确认重试时再核实一次。
            steps[-1].error = card.error = evidence.failure.error_message
        actions: list[Action] = []
        if reverify_allowed(snapshot):
            actions.append("REVERIFY")
        elif manual_retry_allowed(snapshot, evidence):
            actions.append("RETRY")
        previous = self.store.previous_reports(snapshot.report, actor=actor) if snapshot.report else ()
        return TaskDetail(
            **card.model_dump(), session_id=run.session_id, criteria=run.criteria,
            repository=run.repository, target_branch=run.target_branch,
            retries_left=run.retries_left, steps=steps, base_sha=self._base_sha(snapshot),
            candidate_sha=run.candidate_sha,
            source_branch=snapshot.candidate.source_branch if snapshot.candidate else None,
            report=self._report_view(snapshot.report) if snapshot.report else None,
            previous_reports=[self._report_view(report) for report in previous],
            decision=snapshot.approval.decision if snapshot.approval else None,
            delivery=DeliveryView.model_validate(snapshot.operation, from_attributes=True)
            if snapshot.operation else None,
            # diff_ref 是内部引用。这里只展示报告和交付回执，不把 Git 工作区路径发给浏览器。
            diff=None, allowed_actions=actions,
            last_seq=snapshot.last_seq,
        )

    def cost(self, run_id: int, *, actor: str) -> TaskCostView:
        # 与看板使用同一个数据库。仓储在读取明细前校验归属，计量规则与命令行共用。
        reporter = TaskCostReporter(store=SQLiteUsageStore(path=self.store.path, read_as=actor))
        try:
            report = reporter.for_task(run_id)
        except KeyError as exc:
            raise HTTPException(404, "没有找到该任务") from exc
        return TaskCostView.model_validate(report, from_attributes=True)

    def reverify(self, run_id: int, command: ReverifyTask, *, actor: str) -> TaskReceipt:
        snapshot = self._snapshot(run_id, actor)
        try:
            version = self.store.reverify(run_id, actor=actor, now=time_ns() // 1_000_000,
                                          **command.model_dump())
        except RetryConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return TaskReceipt(run_id=run_id, session_id=snapshot.run.session_id,
                           status=WorkflowState.VERIFYING, version=version)

    def retry(self, run_id: int, command: RetryTask, *, actor: str) -> TaskReceipt:
        snapshot = self._snapshot(run_id, actor)
        # 取证可能涉及磁盘读取。只有提交人能触发，取证时不占用数据库写锁。
        evidence = self.verify_paused(snapshot) if snapshot.run.version == command.expected_version else None
        try:
            version = self.store.retry(run_id, actor=actor, request_id=command.request_id,
                                       expected_version=command.expected_version,
                                       now=time_ns() // 1_000_000, evidence=evidence)
        except RetryConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return TaskReceipt(run_id=run_id, session_id=snapshot.run.session_id,
                           status=WorkflowState.EXECUTING, version=version)

    def events(self, run_id: int, *, actor: str, after_seq: int, limit: int) -> list[EventView]:
        self._snapshot(run_id, actor)
        events = self.store.events(run_id, after_seq=after_seq, limit=limit)
        return [EventView.model_validate(event, from_attributes=True) for event in events]

    def messages(self, run_id: int, turn_id: str, *, actor: str) -> list[MessageView]:
        # 不接受前端传入的会话 ID 或文件路径，错配轮次与不存在的任务统一返回 404。
        ref = self.store.find_turn(run_id, turn_id, actor=actor)
        if ref is None:
            raise HTTPException(404, "未找到可查看的执行轮次")
        if self.read_turn is None:
            raise HTTPException(503, "尚未配置会话读取器")
        try:
            # 此时任务库的读事务已经结束，读取其他存储不会占用工作流数据库的锁。
            messages = self.read_turn(ref)
        except TranscriptUnavailable as exc:
            logger.error("读取会话失败 | run_id=%s，step_id=%s\n%s",
                         run_id, ref.step_id, exception_trace(exc))
            raise HTTPException(503, "无法读取本轮消息，请检查会话归档与服务端配置") from exc
        return [MessageView.model_validate(message, from_attributes=True) for message in messages]
