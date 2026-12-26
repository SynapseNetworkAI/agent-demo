"""把两种 Harness 的已保存消息转换成只读视图。禁止调用模型、执行工具或读取其他轮次。"""

import re
import sqlite3
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from ..config import DeepSeekProfile, LocalProfile, WorkflowSettings
from ..workflow.domain.entities import TurnReference
from .deepseek_archive import turn_events


class TranscriptUnavailable(Exception):
    """依赖或归档异常。与用户没有权限、已清理历史三种情况分开处理。"""


@dataclass(frozen=True, slots=True)
class VisibleMessage:
    position: int
    role: Literal["user", "assistant", "tool"]
    text: str
    call_id: str | None = None
    tool_name: str | None = None


# 只处理允许展示的文本块。出现敏感字段的一整行都隐藏，避免漏出带空格的值。
_SECRET = re.compile(
    r"authorization|(?:api[-_ ]?key|access[-_ ]?key|token|secret|password|passwd|cookie|密码|密钥)"
    r"""["']?\s*[:=：]|bearer\s+\S+|(?:sk-|gh[pousr]_|github_pat_)[\w-]{6,}"""
    r"|://[^/\s]+:[^/\s]+@|-----BEGIN .*PRIVATE KEY", re.I,
)
_PATH = re.compile(r"""(?:/(?:Users|home|private|tmp|var|root)/|(?<!\w)[a-zA-Z]:[\\/]|~/)[^\s'"<>]+""")


def _preview(text: str) -> str:
    """展示有限长度的脱敏摘要，不把完整归档当成响应返回。"""
    if "PRIVATE KEY-----" in text:
        return "含密钥的消息已隐藏"
    lines = ["[敏感内容已隐藏]" if _SECRET.search(line) else _PATH.sub("[本机路径]", line)
             for line in text[:2000].splitlines()]
    return "\n".join(lines) + ("…" if len(text) > 2000 else "")


def _tool(position: int, call_id: str, name: str, *, result: bool) -> VisibleMessage:
    # 参数可能含密钥或源码，结果可能含命令输出。只保留工具名、关联编号和动作。
    if not re.fullmatch(r"[\w.:-]{1,128}", call_id) or _SECRET.search(call_id):
        raise ValueError("工具调用编号无效")
    if not re.fullmatch(r"[\w.:-]{1,128}", name) or _SECRET.search(name):
        name = "tool"
    if result:
        return VisibleMessage(position, "tool", "工具已返回，原始结果已隐藏", call_id, name)
    return VisibleMessage(position, "assistant", "调用工具，参数已隐藏", call_id, name)


def _deepseek(profile: DeepSeekProfile, ref: TurnReference) -> Iterator[VisibleMessage]:
    # 一条 assistant/message 里可能有多个工具请求。以真正的 tool/call 事件为准，
    # 通过 callId 配对并行返回的结果，不重复显示模型内容块里的 tool-call。
    calls: dict[str, str] = {}
    for position, event in turn_events(profile, ref):
        kind, data = event["type"], event["data"]
        if kind == "tool/call":
            call_id = data["callId"]
            if call_id in calls:
                raise ValueError("同一轮工具调用编号重复")
            calls[call_id] = data["name"]
            yield _tool(position, call_id, calls[call_id], result=False)
        elif kind == "tool/result":
            call_id = data["message"]["toolCallId"]
            yield _tool(position, call_id, calls.pop(call_id), result=True)
        else:
            user = kind == "user/message"
            message = data if user else data["message"]
            # SDK 会把系统提醒也包装成 user/message，只展示真正的用户输入。
            if user and message.get("source", {}).get("kind") != "user":
                continue
            # 不读取 reasoning、工具参数、回放元数据和系统消息。
            body = "\n".join(block["text"] for block in message["content"] if block["type"] == "text")
            if body.strip():
                yield VisibleMessage(position, "user" if user else "assistant", _preview(body))


def _local(ref: TurnReference) -> Iterator[VisibleMessage]:
    # 自研 SDK 是可选依赖，DeepSeek 部署不需要安装，也不需要连接自研会话库。
    from agent_harness import AgentHarness

    for position, message in AgentHarness().read_turn(ref.sdk_session_id, ref.turn_id):
        if message.call_id or message.tool_name or message.role == "tool":
            yield _tool(position, message.call_id or "", message.tool_name or "tool",
                        result=message.role == "tool")
        elif message.role in ("user", "assistant"):
            yield VisibleMessage(position, message.role, _preview(message.text))


def read_messages(settings: WorkflowSettings, ref: TurnReference) -> list[VisibleMessage]:
    """只使用执行时的配置。缺失的历史可以为空，损坏的归档不能假装是空对话。"""
    try:
        profile = settings.profile(ref.harness_profile)
        if isinstance(profile, DeepSeekProfile):
            return list(_deepseek(profile, ref))
        if isinstance(profile, LocalProfile):
            return list(_local(ref))
        raise ValueError("未知会话来源")
    except (OSError, ImportError, sqlite3.Error, subprocess.SubprocessError, RuntimeError,
            ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TranscriptUnavailable("请检查会话存储、归档格式或读取依赖") from exc
