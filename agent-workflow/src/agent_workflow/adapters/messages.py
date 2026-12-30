"""把两种 Harness 的已保存消息转换成只读视图。禁止调用模型、执行工具或读取其他轮次。"""

import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from typing import Literal

from agent_harness_sdk.archive import TurnMessage, local_messages

from ..config import CodexProfile, DeepSeekProfile, LocalProfile, WorkflowSettings
from ..workflow.domain.entities import TurnReference
from .deepseek_archive import read_turn
from .ownership import matches_workspace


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


def _visible(message: TurnMessage) -> VisibleMessage:
    """工作流保留页面展示政策，SDK 负责读取与调用配对。"""
    if message.call_id is not None or message.tool_name is not None or message.role == "tool":
        return _tool(message.position, message.call_id or "", message.tool_name or "tool",
                     message.content, result=message.role == "tool")
    if not isinstance(message.content, str):
        raise ValueError("普通消息缺少文本")
    return VisibleMessage(message.position, message.role, _preview(message.content))


def read_messages(settings: WorkflowSettings, ref: TurnReference) -> list[VisibleMessage]:
    """只使用执行时的配置。缺失的历史可以为空，损坏的归档不能假装是空对话。"""
    try:
        # 执行后系统默认配置可能已经切换，回放仍要查原记录指向的存储。
        # 在 try 内用 list 消费生成器，确保最后一条损坏时也能统一报错，避免展示半截对话。
        profile = settings.profile(ref.harness_profile)
        if isinstance(profile, DeepSeekProfile):
            return [_visible(row) for row in read_turn(profile, ref)]
        if isinstance(profile, CodexProfile):
            # API 仅在查询 Codex 历史时加载可选 SDK，不恢复线程，也不执行用户输入。
            from agent_harness_sdk.providers.codex import codex_messages

            rows = codex_messages(
                home=profile.home_root, session_id=ref.sdk_session_id, turn_id=ref.turn_id,
                authorize=lambda cwd: matches_workspace(cwd, profile.workspace_root, ref),
            )
            return [_visible(row) for row in rows]
        if isinstance(profile, LocalProfile):
            rows = local_messages(session_id=ref.sdk_session_id, turn_id=ref.turn_id)
            return [_visible(row) for row in rows]
        raise ValueError("未知会话来源")
    except (OSError, ImportError, sqlite3.Error, subprocess.SubprocessError, RuntimeError,
            ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TranscriptUnavailable("请检查会话存储、归档格式或读取依赖") from exc
