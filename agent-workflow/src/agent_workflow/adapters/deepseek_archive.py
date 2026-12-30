"""历史任务的工作区归属核验和补充证据。归档格式及事件解析属于公共 SDK。"""

import logging
import subprocess
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from agent_harness_sdk.archive import TurnMessage, deepseek_messages, first_rejection

from ..config import DeepSeekProfile, WorkflowSettings
from ..workflow.domain.entities import AttemptErrorCode, AttemptStatus, TurnReference
from ..workflow.domain.recovery import RetryEvidence
from ..workflow.domain.store import RunSnapshot
from ..workflow.execution.executor import attempt_failure
from .ownership import matches_workspace

logger = logging.getLogger(__name__)


def _matches_migrated_archive(profile: DeepSeekProfile, ref: TurnReference,
                              cwd: Path, digest: str) -> bool:
    """只读展示时允许已核对的旧归档。旧路径仅用于比较，不用于打开文件或授权重试。"""
    # 旧归档写死了创建时的 cwd。离线搬迁时以解压内容的 SHA-256 登记当时的工作根目录。
    # 仅复制另一份同名文件、篡改消息或伪造路径后缀都无法复用这条记录。
    proof = profile.home_root.parent / "archive-origins" / digest
    if proof.resolve() != proof or not proof.is_file() or proof.stat().st_size > 4096:
        return False
    original = Path(proof.read_text(encoding="utf-8").strip())
    return original.is_absolute() and ".." not in original.parts and matches_workspace(cwd, original, ref)


def read_turn(profile: DeepSeekProfile, ref: TurnReference) -> Iterator[TurnMessage]:
    """任务独有的路径和历史迁移规则只在这里核验。"""
    def authorize(cwd: Path, digest: str) -> bool:
        return (matches_workspace(cwd, profile.workspace_root, ref)
                or _matches_migrated_archive(profile, ref, cwd, digest))

    return deepseek_messages(home_root=profile.home_root, namespace=ref.session_id,
                             session_id=ref.sdk_session_id, turn=ref.external_turn, authorize=authorize)


def verify_paused(snapshot: RunSnapshot, settings: WorkflowSettings) -> RetryEvidence | None:
    """旧日志只有 HTTP 状态，不能据此重发。仅在未绑定的首轮核实完整事件和目录归属。

    这是旧格式的可选只读入口。新失败由适配器当场归类，不依赖本机解压工具。
    GET 只显示核实结果，POST 在事务外重新核实，写事务内还会比对原尝试和版本。
    """
    # 只补查旧版首次失败且尚未绑定外部会话的任务。重复尝试或已绑定的会话可能有历史副作用。
    run, last = snapshot.run, snapshot.failed_attempt
    profile = settings.profiles.get(run.harness_profile)
    if (not isinstance(profile, DeepSeekProfile) or not last or run.external_session_id is not None
            or last.status is not AttemptStatus.UNKNOWN or last.error_code is not AttemptErrorCode.INTERRUPTED
            or last.attempt_no != 1 or last.finish_reason != "error" or last.harness_profile != profile.name
            or not last.sdk_session_id):
        return None
    try:
        sid = str(UUID(run.session_id))
        evidence = first_rejection(home_root=profile.home_root, namespace=sid,
                                   session_id=last.sdk_session_id, workspace=profile.workspace_root / sid)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        logger.warning("旧会话核实失败，保持暂停 | run_id=%s，原因=%s", run.run_id, type(exc).__name__)
        return None
    if evidence is None:
        return None
    failure = attempt_failure(evidence)
    return RetryEvidence(last, failure) if failure.status is AttemptStatus.FAILED else None
