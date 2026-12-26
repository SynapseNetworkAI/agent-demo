"""任务看板的 FastAPI 入口。运行 uv run uvicorn agent_workflow.api.main:app 后打开 /docs。

本机单用户版开放任务提交和查询。审批、远端核对与消息脱敏接口留作手写练习。
导入该模块不会连接数据库、启动 Worker、读取模型配置或执行建表脚本。
"""

import logging
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from ..config import get_settings
from ..workflow.diagnostics import exception_trace
from ..workflow.sqlite_tasks import SQLiteTaskStore
from ..workflow.state import WorkflowState
from .board import LocalTaskBoard
from .service import TaskBoard
from .schemas import (
    CreateTask, DecideTask, EventView, Identifier, MessageView, ReconcileTask,
    RunId, TaskDetail, TaskPage, TaskReceipt,
)

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Agent 任务看板",
    version="0.1.0",
    description="本机单用户看板。任务提交后等待 Worker 领取。审批、核对和消息脱敏待实现。",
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
    return LocalTaskBoard(SQLiteTaskStore(path, profile=get_settings().default_profile))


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
    """只列出可见任务。状态筛选使用工作流枚举，前端再把九种状态分到四列。"""
    return board.list_tasks(actor=actor, status=status, q=q, offset=offset, limit=limit)


@router.get("/{run_id}", response_model=TaskDetail, responses=NOT_FOUND,
            summary="查看任务详情和验收证据")
def task_detail(run_id: RunId, board: Board, actor: Actor) -> TaskDetail:
    """返回同一版本的步骤、差异、报告、操作权限与交付状态。"""
    return board.detail(run_id, actor=actor)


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
            responses=NOT_FOUND | PENDING, summary="查看一次 Agent Loop 的消息")
def turn_messages(run_id: RunId, turn_id: Identifier) -> list[MessageView]:
    """只展示指定轮次的脱敏消息，按 position 排序，用 call_id 关联工具请求和结果。"""
    raise HTTPException(501, "待接入 TaskService.messages")


# 先定义完所有路由再挂载，确保 OpenAPI 中包含完整的接口清单。
app.include_router(router)
