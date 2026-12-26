"""只读取旧版误记为 UNKNOWN 的首次请求拒绝。不导入 SDK，不启动 Agent，不写会话。"""

import json
import logging
import re
import subprocess
from pathlib import Path
from uuid import UUID

from ..config import DeepSeekProfile, WorkflowSettings
from ..workflow.entities import AttemptErrorCode, AttemptStatus
from ..workflow.recovery import RetryEvidence
from ..workflow.store import RunSnapshot
from .deepseek_failure import describe_failure

logger = logging.getLogger(__name__)
_MAX_BYTES = 2 * 1024 * 1024  # 仅读取短小的首轮失败记录。过大、损坏或缺失时继续暂停。


def _read_events(path: Path) -> list[dict]:
    """旧 SDK 仅留下 zstd 压缩事件。限制解压体积，不在控制台输出任何会话正文。"""
    with path.open("rb") as source, subprocess.Popen(
        ["zstd", "-qdc", "-M8MB"], stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        raw = process.stdout.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            process.kill()
            return []
        if process.wait(timeout=2) != 0:
            return []
    events = [json.loads(line) for line in raw.splitlines()]
    if any(not isinstance(e, dict) or not isinstance(e.get("type"), str) for e in events):
        return []
    return events


def verify_paused(snapshot: RunSnapshot, settings: WorkflowSettings) -> RetryEvidence | None:
    """旧日志只有 HTTP 状态，不能据此重发。仅在未绑定的首轮核实完整事件和目录归属。

    这是旧格式的可选只读入口。新失败由适配器当场归类，不依赖本机解压工具。
    GET 只显示核实结果，POST 在事务外重新核实，写事务内还会比对原尝试和版本。
    """
    run, last = snapshot.run, snapshot.failed_attempt
    profile = settings.profiles.get(run.harness_profile)
    if (not isinstance(profile, DeepSeekProfile) or not last or run.external_session_id is not None
            or last.status is not AttemptStatus.UNKNOWN or last.error_code is not AttemptErrorCode.INTERRUPTED
            or last.attempt_no != 1 or last.finish_reason != "error" or last.harness_profile != profile.name
            or not last.sdk_session_id or not re.fullmatch(r"session-[0-9a-f]{32}", last.sdk_session_id)):
        return None
    try:
        # 只使用数据库的 UUID 和经过格式验证的 SDK ID。禁止软链接将读取范围移出受控目录。
        sid = str(UUID(run.session_id))
        folder = profile.home_root / sid / "sessions"
        if folder.resolve() != folder or not folder.is_dir():
            return None
        paths = list(folder.glob(f"*/{last.sdk_session_id}/session.v4.jsonl.zstd"))
        if len(paths) != 1 or paths[0].resolve() != paths[0] or not paths[0].is_file():
            return None
        if paths[0].stat().st_size > _MAX_BYTES:
            return None
        events = _read_events(paths[0])
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        logger.warning("旧会话核实失败，保持暂停 | run_id=%s，原因=%s", run.run_id, type(exc).__name__)
        return None

    header = {"type": "session", "version": 4, "id": last.sdk_session_id,
              "cwd": str(profile.workspace_root / sid), "isSeeded": False}
    if not events or any(events[0].get(k) != v for k, v in header.items()):
        return None
    # 首次启动前写入的权限元数据可以忽略，任何执行工具或其他轮次都必须保留给分类器。
    turn = [e for e in events[1:] if e["type"] not in {"permission/preset", "sandbox/mode", "approval/policy"}]
    contexts = [e.get("data") for e in turn if e["type"] == "request/context"]
    if len(contexts) != 1 or not isinstance(contexts[0], dict) or not isinstance(contexts[0].get("model"), str):
        return None
    if not any(e["type"] == "turn/start" and e.get("data") == {"turn": 1} for e in turn):
        return None
    failure = describe_failure(turn, "error", contexts[0]["model"])
    return RetryEvidence(last, failure) if failure.status is AttemptStatus.FAILED else None
