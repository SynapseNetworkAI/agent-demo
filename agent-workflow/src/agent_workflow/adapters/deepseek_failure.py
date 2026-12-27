"""把 DeepSeek 的终态事件转成可公开的执行证据。看板和调度器都不需要认识 SDK 协议。"""

from collections.abc import Sequence

from ..workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from ..workflow.execution.health import public_model_id

# 只翻译已知错误。不能把 error.message 原样传给日志、数据库和前端。
_HINTS = {
    "INVALID_REQUEST": "请求参数不合法，请检查模型 ID 和工具参数",
    "AUTH": "认证失败，请检查 API 密钥及其所属服务",
    "PERMISSION_DENIED": "权限不足，请检查模型和工具权限",
    "RATE_LIMIT": "模型服务限流，请核对额度和请求频率",
    "TIMEOUT": "等待模型响应超时，请先核对执行记录",
    "NETWORK": "网络连接异常，请检查服务地址和网络",
    "SERVER": "模型服务内部错误，请核对服务状态和本轮执行记录",
}
_FINISH = {"error", "cancelled", "canceled", "interrupted", "timeout", "failed", "max_steps"}


def _first_request_rejected(events: Sequence[dict], error: dict) -> bool:
    """只认一次完整的首步拒绝。HTTP 400 本身不能证明之前没有执行过写工具。

    0.3.0rc2 会记录 turn、step 和 assistant/attempt。只允许请求准备事件，
    且唯一的输出必须是失败的 finish。出现工具、额外步骤或未知事件时保守暂停。
    """
    metadata = {"agent/inbox/spliced", "system/message", "user/message", "request/header",
                "request/context", "session/title"}
    # 只剔除已知的准备事件。保留原有顺序，后面的精确匹配会拒绝额外的模型响应和工具调用。
    core = [e for e in events if e.get("type") not in metadata]
    if [e.get("type") for e in core] != [
        "turn/start", "step/start", "assistant/attempt", "step/end", "turn/end",
    ]:
        return False
    data = [e.get("data") for e in core]
    if not all(isinstance(item, dict) for item in data):
        return False
    # 即使事件类型和顺序相符，也要排除跨轮拼接，以及第一步已成功、第二步才被拒绝的情况。
    turn = data[0].get("turn")
    if type(turn) is not int or turn < 1 or any(item.get("turn") != turn for item in data):
        return False
    if any(item.get("step") != 1 for item in data[1:4]):
        return False
    # 流里只能有一条失败结束记录，且原因须与整轮终态一致。出现部分输出就无法证明首步被拒。
    match data[2].get("stream"):
        case [{"type": "chunk", "chunk": {"type": "finish", "reason":
              {"kind": "error", "failure": failure}}}]:
            return failure == error and data[-1]["reason"].get("kind") == "error"
    return False


def describe_failure(events: Sequence[dict], finish_reason: str, model: str) -> AttemptFailure:
    """从最后一个 turn/end 提取安全字段。是否允许重做另由完整事件序列证明。"""
    finish = finish_reason if finish_reason in _FINISH else "unknown"
    terminal = next((e for e in reversed(events) if e.get("type") == "turn/end"), {})
    data = terminal.get("data")
    reason = data.get("reason") if isinstance(data, dict) else None
    error = reason.get("error") if isinstance(reason, dict) else None
    error = error if isinstance(error, dict) else {}
    code, status = error.get("code"), error.get("status")
    message = f"DeepSeek 未完成，结束原因={finish}，模型={public_model_id(model)}"
    if type(status) is int and 400 <= status <= 599:
        message += f"，HTTP {status}"
    if isinstance(code, str) and code in _HINTS:
        hint = _HINTS[code]
        # 只用协议固定提示选择中文文案，不拼接服务端原文，也不用文案判断是否重试。
        raw = error.get("message")
        if (code == "INVALID_REQUEST" and isinstance(raw, str)
                and raw.startswith("The supported API model names are ")):
            hint = "模型 ID 不受支持，请按 /models 返回的 id 修正配置"
        message += f"，错误码={code}。{hint}"

    # 按模型请求明确被拒绝处理。自动重发无法修正配置，等待人工确认后才能回到队列。
    if (finish == "error" and type(status) is int and isinstance(code, str)
            and (status, code) in {(400, "INVALID_REQUEST"), (401, "AUTH"), (403, "PERMISSION_DENIED")}
            and _first_request_rejected(events, error)):
        return AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.SDK_REJECTED,
                              error_message=message, finish_reason=finish)

    # 超时只解释了为何失去回执。工具可能已经修改文件，保留 UNKNOWN 让恢复流程核实副作用。
    timed_out = finish == "timeout" or code == "TIMEOUT"
    return AttemptFailure(status=AttemptStatus.UNKNOWN,
                          error_code=AttemptErrorCode.TIMEOUT if timed_out else AttemptErrorCode.INTERRUPTED,
                          error_message=message, finish_reason=finish)
