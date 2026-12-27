"""只读 DeepSeek v4 本地归档。消息查看与旧版失败取证共用文件检查，不启动 SDK。"""

import hashlib
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

from ..config import DeepSeekProfile, WorkflowSettings
from ..workflow.domain.entities import AttemptErrorCode, AttemptStatus, TurnReference
from ..workflow.domain.recovery import RetryEvidence
from ..workflow.domain.store import RunSnapshot
from .deepseek_failure import describe_failure

logger = logging.getLogger(__name__)
_MAX_BYTES = 2 * 1024 * 1024  # 仅读取短小的首轮失败记录。过大、损坏或缺失时继续暂停。


def _session_file(profile: DeepSeekProfile, sid: str, sdk_id: str) -> Path | None:
    """仅允许工单目录中唯一匹配的普通文件。拒绝路径穿越、符号链接和歧义归档。"""
    if not re.fullmatch(r"session-[0-9a-f]{32}", sdk_id):
        raise ValueError("SDK 会话编号不合法")
    folder = profile.home_root / str(UUID(sid)) / "sessions"
    if folder.resolve() != folder:
        raise ValueError("会话目录不合法")
    # 目录按创建时间分层。同一个 SDK 编号若命中多份归档，不能按文件时间猜测哪份属于本任务。
    paths = list(folder.glob(f"*/{sdk_id}/session.v4.jsonl.zstd"))
    if not paths:
        return None
    if len(paths) != 1 or paths[0].resolve() != paths[0] or not paths[0].is_file():
        raise ValueError("会话归档无法安全定位")
    return paths[0]


def _read_events(path: Path, *, limit: int = _MAX_BYTES) -> tuple[list[dict], str]:
    """限制压缩和解压体积。PyCharm 启动时 PATH 可能不包含 Homebrew。"""
    if path.stat().st_size > limit:
        raise ValueError("会话归档过大")
    zstd = shutil.which("zstd") or shutil.which("zstd", path="/opt/homebrew/bin:/usr/local/bin")
    if not zstd:
        raise FileNotFoundError("缺少 zstd")
    with path.open("rb") as source, subprocess.Popen(
        [zstd, "-qdc", "-M8MB"], stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        # 多读一个字节才能区分恰好达到上限和实际超限，避免将截断的归档当成完整证据。
        raw = process.stdout.read(limit + 1)
        if len(raw) > limit:
            process.kill()
            raise ValueError("解压后的会话过大")
        if process.wait(timeout=2) != 0:
            raise ValueError("会话解压失败")
    events = [json.loads(line) for line in raw.splitlines()]
    if not events or any(not isinstance(e, dict) or not isinstance(e.get("type"), str) for e in events):
        raise ValueError("会话事件格式不正确")
    # 指纹和展示内容来自同一次有上限的解压，避免二次读文件时被换成另一份归档。
    return events, hashlib.sha256(raw).hexdigest()


def _matches_workspace(cwd: Path, root: Path, ref: TurnReference) -> bool:
    """执行完的工作树已回收，只按完整路径校验会话、步骤与租约代次。"""
    if cwd == root / ref.session_id:
        return True  # 早期只读模式没有独立工作树。
    return (cwd.name == "source" and cwd.parent.parent == root / "runs" / ref.session_id
            and cwd.parent.name.startswith(f"{ref.step_id}-e{ref.epoch}-"))


def _matches_migrated_archive(profile: DeepSeekProfile, ref: TurnReference,
                              cwd: Path, digest: str) -> bool:
    """只读展示时允许已核对的旧归档。旧路径仅用于比较，不用于打开文件或授权重试。"""
    # 旧归档写死了创建时的 cwd。离线搬迁时以解压内容的 SHA-256 登记当时的工作根目录。
    # 仅复制另一份同名文件、篡改消息或伪造路径后缀都无法复用这条记录。
    proof = profile.home_root.parent / "archive-origins" / digest
    if proof.resolve() != proof or not proof.is_file() or proof.stat().st_size > 4096:
        return False
    original = Path(proof.read_text(encoding="utf-8").strip())
    return original.is_absolute() and ".." not in original.parts and _matches_workspace(cwd, original, ref)


def turn_events(profile: DeepSeekProfile, ref: TurnReference) -> list[tuple[int, dict]]:
    """返回目标轮次的有序事件。只有完整的、已结束的轮次可以展示。

    DeepSeek 的 user/message 没有 turn 字段，必须按 turn/start 到 turn/end 切片。
    归档序号保留为 position。与其他轮次隔离，不能按「最后一次回答」猜测。
    """
    path = _session_file(profile, ref.session_id, ref.sdk_session_id)
    if path is None or ref.external_turn is None:
        return []
    events, digest = _read_events(path, limit=16 * 1024 * 1024)
    header = events[0]
    if (header.get("type") != "session" or header.get("version") != 4
            or header.get("id") != ref.sdk_session_id or header.get("isSeeded") is not False):
        raise ValueError("会话头与任务不符")

    # 独立工作树在执行完后已回收。只比较归档中的目录归属，不要求源代码仍在磁盘上。
    cwd = Path(header.get("cwd", ""))
    if (not _matches_workspace(cwd, profile.workspace_root, ref)
            and not _matches_migrated_archive(profile, ref, cwd, digest)):
        raise ValueError("会话工作区与任务不符")

    selected = []
    # active 表示正在读取目标轮，finished 表示已经收到成功终态。
    # 成功后继续扫描，才能发现归档后面又出现同一轮编号的异常情况。
    active = finished = False
    for pos, event in enumerate(events[1:]):
        kind, data = event["type"], event.get("data")
        if kind == "turn/start":
            if active or not isinstance(data, dict) or type(data.get("turn")) is not int:
                raise ValueError("轮次边界不完整")
            active = data["turn"] == ref.external_turn
            if active and finished:
                raise ValueError("目标轮次重复")
        elif active and kind in {"user/message", "assistant/message", "tool/call", "tool/result", "turn/end"}:
            if not isinstance(data, dict):
                raise ValueError("消息事件格式不正确")
            # 用户输入可以只靠起止事件确定归属。其他事件必须带有匹配的轮次号，避免混入相邻轮。
            if kind != "user/message" or "turn" in data:
                if type(data.get("turn")) is not int or data["turn"] != ref.external_turn:
                    raise ValueError("事件轮次与执行记录不符")
            if kind == "turn/end":
                if data.get("reason", {}).get("kind") != "completed":
                    raise ValueError("没有成功的轮次结束事件")
                finished, active = True, False
            else:
                selected.append((pos, event))
    if not finished:
        raise ValueError("目标轮次缺失或不完整")
    return selected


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
            or not last.sdk_session_id or not re.fullmatch(r"session-[0-9a-f]{32}", last.sdk_session_id)):
        return None
    try:
        # 只使用数据库的 UUID 和经过格式验证的 SDK ID。禁止软链接将读取范围移出受控目录。
        sid = str(UUID(run.session_id))
        path = _session_file(profile, sid, last.sdk_session_id)
        if path is None:
            return None
        events, _ = _read_events(path)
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
    # 复用在线执行时的拒绝判定。证据不足就不开放重试，读取归档本身也不会修改任务状态。
    failure = describe_failure(turn, "error", contexts[0]["model"])
    return RetryEvidence(last, failure) if failure.status is AttemptStatus.FAILED else None
