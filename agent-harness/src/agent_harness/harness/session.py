"""SDK 会话句柄只暴露 id 和 run，内部的消息、模型、工具以及存储连接由 SDK 管理。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from ..context import ContextManager
from ..contracts import Message
from ..session import Session, SessionManager
from ..session.manager import MissingSession
from ..session.store import restore_session, validate_turn
from .errors import DeadlineExceeded, HarnessError, SessionNotFound, StepLimitReached
from .result import EngineResult, RunResult
from .usage import collect_usage, total_usage

if TYPE_CHECKING:
    from .sdk import AgentHarness


@dataclass(slots=True, kw_only=True)
class HarnessSession:
    """同一会话可连续提问。每次执行单独打开连接，不与其他会话共享消息列表。"""

    _harness: "AgentHarness"
    _id: str
    _resume: bool
    workspace: Path | None = None  # 预留给受控工具，不切换宿主进程的工作目录。
    _memory: tuple[Message, ...] = field(default=(), init=False, repr=False)

    @property
    def id(self) -> str:
        return self._id

    @contextmanager
    def _open(self) -> Iterator[Session]:
        config = self._harness.settings.session
        if config.storage == "memory" or not config.auto_save:
            # 无持久化时，只有当前句柄能继续对话。失败的半轮不会污染下次提问。
            session = restore_session(self.id, self._memory)
            yield session
            self._memory = session.snapshot()
            return
        try:
            with SessionManager(config).open(self.id, require_existing=self._resume) as session:
                # SDK 仅在首轮保存成功后允许跨句柄恢复。只有会话行而没有历史时也要暂停。
                if self._resume and not session.message_count:
                    raise SessionNotFound("SDK 会话没有可恢复的历史")
                if not self._resume and session.message_count:
                    raise HarnessError("新会话编号与现有历史冲突")
                yield session
        except MissingSession as exc:
            raise SessionNotFound("SDK 会话不存在，不能恢复") from exc

    def _execute(self, prompt: str) -> EngineResult:
        from .. import engine
        from ..models.factory import create_model

        client = self._harness
        settings = client.settings
        with self._open() as session:
            model = client.model
            if model is None:
                model = create_model(client.registry, settings.model)
            start = session.message_count
            with ContextManager.open(model, settings) as context:
                result = engine.run(
                    prompt, model, client.registry.tools(), session=session, context_manager=context,
                    max_steps=settings.agent.max_steps, timeout=settings.agent.timeout,
                )
            # 以引擎返回的 ID 校验本次新增消息，禁止从裁剪后的模型输入反推编号。
            validate_turn(result.turn_id, session.snapshot(start))
            if not result.answer.strip():
                # 在自动保存前拒绝空答复，避免工作流拒绝绑定时仍留下无效对话。
                raise HarnessError("Agent 未返回有效的最终回答")
        # SQLite 提交失败时不会走到这里，不能提前报告成功。
        self._resume = True
        return result

    def run(self, prompt: str) -> RunResult:
        """执行一轮。引擎限额中断先退出保存上下文，再将原因返回给调用方。"""
        if not prompt.strip():
            raise ValueError("输入不能为空")
        started = monotonic()
        with collect_usage() as samples:
            try:
                result = self._execute(prompt)
            except (DeadlineExceeded, StepLimitReached) as exc:
                result = exc.result
            except HarnessError:
                raise
            except Exception as exc:
                # 保留异常链供本机排查。调用方无需识别模型、工具和数据库的异常类型。
                raise HarnessError("Agent 执行或保存失败，请核对本次调用") from exc
        return RunResult(
            session_id=self.id, turn_id=result.turn_id, final_response=result.answer,
            finish_reason=result.finish_reason, model_calls=result.model_calls,
            tool_calls=result.tool_calls, usage=total_usage(samples),
            duration_ms=int((monotonic() - started) * 1000),
        )
