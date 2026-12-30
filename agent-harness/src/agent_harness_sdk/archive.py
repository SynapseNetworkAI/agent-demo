"""只读会话归档。仅返回本轮可见的消息，不启动模型、不返回推理块和系统指令。

归档格式由适配层理解，宿主传入工作目录核验函数，业务权限和最终脱敏仍由宿主决定。
"""

import hashlib
import json
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from .errors import Failure
from .providers.deepseek_failure import describe_failure


@dataclass(frozen=True, slots=True)
class TurnMessage:
    """对话、工具调用与工具结果的共同视图。原始参数留给调用方按其展示政策脱敏。"""

    position: int
    role: Literal["user", "assistant", "tool"]
    content: object = field(repr=False)
    call_id: str | None = None
    tool_name: str | None = None


_MAX_BYTES = 2 * 1024 * 1024  # 仅读取短小的首轮失败记录。过大、损坏或缺失时继续暂停。


def _session_file(home_root: Path, sid: str, sdk_id: str) -> Path | None:
    """仅允许工单目录中唯一匹配的普通文件。拒绝路径穿越、符号链接和歧义归档。"""
    if not re.fullmatch(r"session-[0-9a-f]{32}", sdk_id):
        raise ValueError("SDK 会话编号不合法")
    folder = home_root / str(UUID(sid)) / "sessions"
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


def _turn_events(home_root: Path, namespace: str, session_id: str, turn: int | None,
                 authorize: Callable[[Path, str], bool]) -> list[tuple[int, dict]]:
    """返回目标轮次的有序事件。只有完整的、已结束的轮次可以展示。

    DeepSeek 的 user/message 没有 turn 字段，必须按 turn/start 到 turn/end 切片。
    归档序号保留为 position。与其他轮次隔离，不能按「最后一次回答」猜测。
    """
    path = _session_file(home_root, namespace, session_id)
    if path is None or turn is None:
        return []
    events, digest = _read_events(path, limit=16 * 1024 * 1024)
    header = events[0]
    if (header.get("type") != "session" or header.get("version") != 4
            or header.get("id") != session_id or header.get("isSeeded") is not False):
        raise ValueError("会话头与任务不符")

    # 独立工作树在执行完后已回收。只比较归档中的目录归属，不要求源代码仍在磁盘上。
    cwd = Path(header.get("cwd", ""))
    if not authorize(cwd, digest):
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
            active = data["turn"] == turn
            if active and finished:
                raise ValueError("目标轮次重复")
        elif active and kind in {"user/message", "assistant/message", "tool/call", "tool/result", "turn/end"}:
            if not isinstance(data, dict):
                raise ValueError("消息事件格式不正确")
            # 用户输入可以只靠起止事件确定归属。其他事件必须带有匹配的轮次号，避免混入相邻轮。
            if kind != "user/message" or "turn" in data:
                if type(data.get("turn")) is not int or data["turn"] != turn:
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


def first_rejection(*, home_root: Path, namespace: str, session_id: str, workspace: Path) -> Failure | None:
    """只接受可归属的第一轮完整拒绝证据。记录缺失或含糊时不能推断失败可重试。"""
    path = _session_file(home_root, namespace, session_id)
    if path is None:
        return None
    events, _ = _read_events(path)
    header = {"type": "session", "version": 4, "id": session_id,
              "cwd": str(workspace), "isSeeded": False}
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
    return describe_failure(turn, "error", contexts[0]["model"])


def _text_blocks(content: str | list[dict]) -> str:
    """只读取可见文本，不展开图片、推理块、工具调用副本或 SDK 元数据。"""
    if isinstance(content, str):
        return content
    return "\n".join(block["text"] for block in content if block["type"] == "text")


def deepseek_messages(*, home_root: Path, namespace: str, session_id: str, turn: int | None,
                      authorize: Callable[[Path, str], bool]) -> Iterator[TurnMessage]:
    """按归档顺序生成指定轮次的可见对话，只展示实际发生的工具事件。"""
    # 一条 assistant/message 里可能有多个工具请求。以真正的 tool/call 事件为准，
    # 通过 callId 配对并行返回的结果，不重复显示模型内容块里的 tool-call。
    calls: dict[str, str] = {}
    for position, event in _turn_events(home_root, namespace, session_id, turn, authorize):
        kind, data = event["type"], event["data"]
        if kind == "tool/call":
            call_id = data["callId"]
            if call_id in calls:
                raise ValueError("同一轮工具调用编号重复")
            calls[call_id] = data["name"]
            yield TurnMessage(position, "assistant", data["arguments"], call_id, calls[call_id])
        elif kind == "tool/result":
            call_id = data["message"]["toolCallId"]
            output = _text_blocks(data["message"]["content"])
            # 返回顺序可能与调用顺序相反。按编号取出并移除，孤立或重复的返回会触发读取错误。
            yield TurnMessage(position, "tool", output, call_id, calls.pop(call_id))
        else:
            user = kind == "user/message"
            message = data if user else data["message"]
            # SDK 会把系统提醒也包装成 user/message，只展示真正的用户输入。
            if user and message.get("source", {}).get("kind") != "user":
                continue
            body = _text_blocks(message["content"])
            if body.strip():
                yield TurnMessage(position, "user" if user else "assistant", body)


def local_messages(*, session_id: str, turn_id: str) -> Iterator[TurnMessage]:
    """只在回放本地会话时加载自研 SDK。读取指定轮次，不创建工作区或启动 Agent。"""
    from agent_harness import AgentHarness

    for position, message in AgentHarness().read_turn(session_id, turn_id, include_tool_text=True):
        if message.role in ("user", "assistant", "tool"):
            yield TurnMessage(position, message.role, message.text, message.call_id, message.tool_name)
