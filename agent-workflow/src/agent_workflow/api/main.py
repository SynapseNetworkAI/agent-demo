"""任务看板的 FastAPI 入口。运行 uv run uvicorn agent_workflow.api.main:app 后打开 /docs。

本机单用户版开放任务提交、查询和安全重试。独立验收与 PR 核对由 Worker 自动推进。
导入该模块不会连接数据库、启动 Worker、读取模型配置或执行建表脚本。
"""

import logging
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from ..adapters.deepseek_archive import verify_paused
from ..adapters.messages import read_messages
from ..config import get_settings
from ..workflow.diagnostics import exception_trace
from ..workflow.persistence.sqlite_tasks import SQLiteTaskStore
from ..workflow.domain.state import WorkflowState
from .board import LocalTaskBoard
from .service import TaskBoard
from .schemas import (
    CreateTask, DecideTask, EventView, Identifier, MessageView, ReconcileTask,
    RetryTask, ReverifyTask, RunId, TaskCostView, TaskDetail, TaskPage, TaskReceipt,
)

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Agent 任务看板",
    version="0.1.0",
    description="本机单用户看板。任务提交后等待 Worker 领取。验收通过后由 Worker 自动创建并核对草稿 PR。",
)
router = APIRouter(
    prefix="/api/tasks",
    tags=["任务工作流"],
    responses={
        403: {"description": "当前身份无权执行此操作"},
        503: {"description": "数据库尚未初始化或暂时无法访问"},
    },
)
NOT_FOUND = {404: {"description": "指定任务或关联记录不存在"}}
CONFLICT = {409: {"description": "版本过期、证据不匹配或同一请求编号对应不同内容"}}
PENDING = {501: {"description": "接口已定义，业务逻辑待手写"}}


def database_path() -> Path:
    """生产读取项目统一配置。测试通过依赖覆盖传入临时库，浏览器不能指定数据库。"""
    return get_settings().database


def get_board(path: Annotated[Path, Depends(database_path)]) -> TaskBoard:
    settings = get_settings()
    return LocalTaskBoard(SQLiteTaskStore(path, profile=settings.default_profile),
                          workspace_root=settings.workspace_root,
                          read_turn=lambda ref: read_messages(settings, ref),
                          repositories=settings.slugs, verify_paused=lambda snapshot: verify_paused(snapshot, settings))


def local_actor() -> str:
    """仅限本机回环地址使用。将来部署多用户版本时，在这里接入身份认证。"""
    return "local"


Board = Annotated[TaskBoard, Depends(get_board)]
Actor = Annotated[str, Depends(local_actor)]


@app.exception_handler(FileNotFoundError)
@app.exception_handler(sqlite3.OperationalError)
async def database_error(request: Request, exc: Exception) -> JSONResponse:
    # 返回 503 后异常不会再交给服务器。只在服务端记录路由模板和调用栈，
    # 不记录带搜索词的原始 URL、请求体或凭据，也不把堆栈发给浏览器。
    route = request.scope.get("route")
    logger.error("任务接口数据库异常 | %s %s\n%s",
                 request.method, getattr(route, "path", "未知路由"), exception_trace(exc))
    return JSONResponse(status_code=503, content={"detail": "数据库不可用，请检查 SQLite 配置和离线建表脚本"})


@router.get("/repositories", response_model=list[str], summary="读取已登记仓库，首次下载由 Worker 执行")
def repositories() -> list[str]:
    return list(get_settings().repositories)


@router.post("", response_model=TaskReceipt, status_code=202, responses=CONFLICT,
             summary="提交一个任务")
def submit_task(command: CreateTask, board: Board, actor: Actor) -> TaskReceipt:
    """提交后只等待任务和首个步骤持久化，把模型执行留给 Worker。"""
    return board.submit(command, actor=actor)


@router.get("", response_model=TaskPage, summary="查询看板卡片")
def list_tasks(
    board: Board, actor: Actor,
    status: WorkflowState | None = None,
    q: Annotated[str | None, Query(max_length=100, description="标题关键词")] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> TaskPage:
    """只列出可见任务。按工单阶段筛选，前端结合末步状态将卡片分列。"""
    return board.list_tasks(actor=actor, status=status, q=q, offset=offset, limit=limit)


@router.get("/{run_id}", response_model=TaskDetail, responses=NOT_FOUND,
            summary="查看任务详情和验收证据")
def task_detail(run_id: RunId, board: Board, actor: Actor) -> TaskDetail:
    """返回同一版本的步骤、差异、报告、操作权限与交付状态。"""
    return board.detail(run_id, actor=actor)


@router.get("/{run_id}/cost", response_model=TaskCostView, responses=NOT_FOUND,
            summary="查看任务和各执行步骤的模型用量与估算费用")
def task_cost(run_id: RunId, board: Board, actor: Actor, response: Response) -> TaskCostView:
    """只读已保存的计量证据。没有明细时仍返回报告，不触发模型或重新计价。"""
    response.headers["Cache-Control"] = "no-store"
    return board.cost(run_id, actor=actor)


@router.post("/{run_id}/reverify", response_model=TaskReceipt, status_code=202,
             responses=NOT_FOUND | CONFLICT, summary="修正验收环境后重新验收原候选")
def reverify_task(run_id: RunId, command: ReverifyTask, board: Board, actor: Actor) -> TaskReceipt:
    """只排队 VERIFY。通过后按既有自动交付流程推送任务分支并创建草稿 PR。"""
    return board.reverify(run_id, command, actor=actor)


@router.post("/{run_id}/retry", response_model=TaskReceipt, status_code=202,
             responses=NOT_FOUND | CONFLICT, summary="修正配置后重新排队失败的执行步骤")
def retry_task(run_id: RunId, command: RetryTask, board: Board, actor: Actor) -> TaskReceipt:
    """提交人确认重试。由 Worker 重新执行模型预检，202 仅表示已成功排队。"""
    return board.retry(run_id, command, actor=actor)


@router.post("/{run_id}/decisions", response_model=TaskReceipt,
             responses=NOT_FOUND | CONFLICT | PENDING, summary="批准或拒绝当前候选")
def decide_task(run_id: RunId, command: DecideTask) -> TaskReceipt:
    """仅针对指定提交及报告做决定。成功表示审批已落库，草稿 PR 仍需后台交付。"""
    raise HTTPException(501, "待接入 TaskService.decide")


@router.post("/{run_id}/reconcile", response_model=TaskReceipt, status_code=202,
             responses=NOT_FOUND | CONFLICT | PENDING, summary="请求核对原交付结果")
def reconcile_task(run_id: RunId, command: ReconcileTask) -> TaskReceipt:
    """只允许核对 UNKNOWN 状态的已有操作，避免网络超时后重复创建草稿。"""
    raise HTTPException(501, "待接入 TaskService.reconcile")


@router.get("/{run_id}/events", response_model=list[EventView], responses=NOT_FOUND,
            summary="增量读取任务时间线")
def task_events(
    run_id: RunId,
    board: Board, actor: Actor,
    after_seq: Annotated[int, Query(ge=0, description="已读序号，不包含该条")] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[EventView]:
    """首次查看历史传 0。增量查询传上次拿到的最后一个 seq。"""
    return board.events(run_id, actor=actor, after_seq=after_seq, limit=limit)


@router.get("/{run_id}/turns/{turn_id}/messages", response_model=list[MessageView],
            responses=NOT_FOUND | {503: {"description": "会话存储或归档暂不可读"}},
            summary="查看一次 Agent Loop 的消息")
def turn_messages(run_id: RunId, turn_id: Identifier, board: Board, actor: Actor,
                  response: Response) -> list[MessageView]:
    """返回此轮的脱敏消息，按 position 排序，call_id 关联工具往返。无可用历史时返回空数组。"""
    response.headers["Cache-Control"] = "no-store"
    return board.messages(run_id, turn_id, actor=actor)


# 先定义完所有路由再挂载，确保 OpenAPI 中包含完整的接口清单。
app.include_router(router)
