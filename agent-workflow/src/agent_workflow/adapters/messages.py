"""把两种 Harness 的已保存消息转换成只读视图。禁止调用模型、执行工具或读取其他轮次。"""

import json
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
    """任务详情的一条可见消息。position 保留源记录顺序，call_id 关联工具请求和返回。"""

    position: int
    role: Literal["user", "assistant", "tool"]
    text: str
    call_id: str | None = None
    tool_name: str | None = None


# 只处理允许展示的文本块。出现敏感字段的一整行都隐藏，避免漏出带空格的值。
_SECRET = re.compile(
    r"authorization|(?:api[-_ ]?key|access[-_ ]?key|token|secret|password|passwd|cookie|密码|密钥)"
    r"""["']?\s*[:=：]|--(?:api[-_]key|token|password|secret)\s+\S+|bearer\s+\S+"""
    r"|(?<!\w)(?:sk-|gh[pousr]_|github_pat_)[\w-]{6,}"
    r"|://[^/\s]+:[^/\s]+@|-----BEGIN .*PRIVATE KEY", re.I,
)
_PATH = re.compile(r"""(?:/(?:Users|home|private|tmp|var|root)/|(?<!\w)[a-zA-Z]:[\\/]|~/)[^\s'"<>]+""")
_HOME = re.compile(r"""(?:/(?:Users|home)/|[a-zA-Z]:[\\/]Users[\\/])[^/\\\s'"<>]+""")


def _redact(text: str) -> str:
    """工具文本中用 ~ 替换用户主目录，保留项目目录、文件名、缩进和末尾内容。"""
    if "PRIVATE KEY-----" in text:
        return "含密钥的消息已隐藏"
    return "\n".join("[敏感内容已隐藏]" if _SECRET.search(line) else _HOME.sub("~", line)
                     for line in text.split("\n"))


def _preview(text: str) -> str:
    """普通对话只返回预览。工具输出需要查看末尾的退出码和错误信息，不走这里。"""
    if "PRIVATE KEY-----" in text:
        return "含密钥的消息已隐藏"
    return _PATH.sub("[本机路径]", _redact(text[:2000])) + ("…" if len(text) > 2000 else "")


def _safe_argument(value: object) -> object:
    """逐字段脱敏，避免一个 token 字段让同一条命令的其他参数也无法查看。"""
    # 字典按键判断敏感项，列表逐个递归。嵌套对象中的密钥也要在转回展示文本前处理。
    if isinstance(value, dict):
        return {_redact(key): "[敏感内容已隐藏]" if _SECRET.search(key + "=") else _safe_argument(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_safe_argument(item) for item in value]
    return _redact(value) if isinstance(value, str) else value


def _arguments(raw: object) -> str:
    """SDK 可能保存 JSON 字符串或已解析的参数对象。非 JSON 的命令也按文本展示。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return _redact(raw)
    return json.dumps(_safe_argument(raw), ensure_ascii=False, indent=2)


def _text_blocks(content: str | list[dict]) -> str:
    """只读取可见文本，不展开图片、推理块、工具调用副本或 SDK 元数据。"""
    if isinstance(content, str):
        return content
    return "\n".join(block["text"] for block in content if block["type"] == "text")


def _tool(position: int, call_id: str, name: str, content: object, *, result: bool) -> VisibleMessage:
    """把工具请求映射为 assistant，把对应输出映射为 tool，保留共同的调用编号。"""
    # 两种 Harness 统一在这里生成展示文本，原始 SDK 消息始终留在服务端。
    if not re.fullmatch(r"[\w.:-]{1,128}", call_id) or _SECRET.search(call_id):
        raise ValueError("工具调用编号无效")
    # 名称只用于展示，异常时可用通用名称。编号用于关联请求与返回，无法用占位符替换。
    if not re.fullmatch(r"[\w.:-]{1,128}", name) or _SECRET.search(name):
        name = "tool"
    if result:
        if not isinstance(content, str):
            raise ValueError("工具输出应为文本")
        return VisibleMessage(position, "tool", _redact(content), call_id, name)
    return VisibleMessage(position, "assistant", _arguments(content), call_id, name)


def _deepseek(profile: DeepSeekProfile, ref: TurnReference) -> Iterator[VisibleMessage]:
    """按归档顺序生成指定轮次的可见对话，只展示实际发生的工具事件。"""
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
            yield _tool(position, call_id, calls[call_id], data["arguments"], result=False)
        elif kind == "tool/result":
            call_id = data["message"]["toolCallId"]
            output = _text_blocks(data["message"]["content"])
            # 返回顺序可能与调用顺序相反。按编号取出并移除，孤立或重复的返回会触发读取错误。
            yield _tool(position, call_id, calls.pop(call_id), output, result=True)
        else:
            user = kind == "user/message"
            message = data if user else data["message"]
            # SDK 会把系统提醒也包装成 user/message，只展示真正的用户输入。
            if user and message.get("source", {}).get("kind") != "user":
                continue
            body = _text_blocks(message["content"])
            if body.strip():
                yield VisibleMessage(position, "user" if user else "assistant", _preview(body))


def _local(ref: TurnReference) -> Iterator[VisibleMessage]:
    """用外部会话编号和本地轮次 ID 精确读取一轮，工具文本统一在展示前脱敏。"""
    # 自研 SDK 是可选依赖，DeepSeek 部署不需要安装，也不需要连接自研会话库。
    from agent_harness import AgentHarness

    for position, message in AgentHarness().read_turn(ref.sdk_session_id, ref.turn_id, include_tool_text=True):
        if message.call_id or message.tool_name or message.role == "tool":
            yield _tool(position, message.call_id or "", message.tool_name or "tool", message.text,
                        result=message.role == "tool")
        elif message.role in ("user", "assistant"):
            yield VisibleMessage(position, message.role, _preview(message.text))


def read_messages(settings: WorkflowSettings, ref: TurnReference) -> list[VisibleMessage]:
    """只使用执行时的配置。缺失的历史可以为空，损坏的归档不能假装是空对话。"""
    try:
        # 执行后系统默认配置可能已经切换，回放仍要查原记录指向的存储。
        # 在 try 内用 list 消费生成器，确保最后一条损坏时也能统一报错，避免展示半截对话。
        profile = settings.profile(ref.harness_profile)
        if isinstance(profile, DeepSeekProfile):
            return list(_deepseek(profile, ref))
        if isinstance(profile, LocalProfile):
            return list(_local(ref))
        raise ValueError("未知会话来源")
    except (OSError, ImportError, sqlite3.Error, subprocess.SubprocessError, RuntimeError,
            ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TranscriptUnavailable("请检查会话存储、归档格式或读取依赖") from exc
