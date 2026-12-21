import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

from agent_core.config import load_settings
from agent_core.session.in_memory import InMemorySession
from agent_core.session.session import Session
from agent_core.session.sqllite import SQLiteSessionStore
from collections.abc import Mapping

from agent_core.contracts import Model, Tool, Message, Answer, Call


# tools 按名称登记本次可用的工具。星号后的 max_steps 只能按关键字传入。
def run(prompt: str, model: Model, tools: Mapping[str, Tool], *, max_steps: int = 8,
        timeout: float | None = None, session: Session | None = None) -> str:
    """执行一次独立任务，返回最终文本。实现步骤见 docs/architecture.md。"""

    # 同步调用无法在中途强制取消，返回后检查时间，再决定是否继续。
    deadline = monotonic() + timeout if timeout is not None else None

    def check_timeout() -> None:
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError("任务超过 agent.timeout 时间预算")

    history = session if session is not None else InMemorySession()
    history.append(Message("user", prompt))
    executed_call_ids = {m.call_id for m in history.snapshot() if m.role == "tool"}
    for step in range(max_steps):
        check_timeout()
        decision = model.decide(history.snapshot())
        check_timeout()

        if not isinstance(decision, (Call, Answer)):
            raise TypeError(f"未知的模型决策类型：{type(decision)}")

        if isinstance(decision, Answer):
            # 保存模型最终回答
            history.append(
                Message(
                    role="assistant",
                    text=decision.text,
                    raw_message=decision.raw_message,
                )
            )
            return decision.text

        if isinstance(decision, Call):

            # 检查工具调用 ID 是否有效
            if not decision.call_id.strip():
                raise ValueError("工具调用 ID 不能为空")

            # 检查是否重复调用
            if decision.call_id in executed_call_ids:
                raise RuntimeError(
                    f"重复的工具调用 ID：{decision.call_id}"
                )
            # 最后一轮不再执行工具
            # 因为已经没有下一轮可以读取工具结果
            if step == max_steps - 1:
                raise RuntimeError(
                    "已达到最大模型决策次数"
                )

            # ==================================================
            # 第六步：查找本地工具
            # ==================================================

            # 根据模型返回的工具名称
            # 从工具注册表中获取对应的 Python 函数
            tool = tools.get(decision.name)
            # 模型可能生成一个不存在的工具名称
            # 只允许执行已注册的工具
            if tool is None:
                raise ValueError(
                    f"未找到已注册工具：{decision.name}"
                )
            # ==================================================
            # 第七步：解析工具参数
            # ==================================================

            # 大模型返回的是 JSON 字符串
            # 需要转换成 Python 字典
            try:
                arguments = json.loads(
                    decision.arguments_json
                )

            except json.JSONDecodeError as exc:
                raise ValueError(
                    "工具参数不是合法的 JSON"
                ) from exc

            # 确认参数是字典
            # 因为后面需要使用 **arguments 解包
            if not isinstance(arguments, dict):
                raise ValueError(
                    "工具参数必须是 JSON 对象"
                )
            # ==================================================
            # 第八步：保存模型的工具调用请求
            # ==================================================

            # 记录本次调用 ID
            executed_call_ids.add(decision.call_id)

            # 将模型提出的工具调用请求写入历史消息
            history.append(
                Message(
                    role="assistant",
                    # 保存原始工具参数
                    text=decision.arguments_json,
                    # 工具调用 ID
                    call_id=decision.call_id,
                    # 工具名称
                    tool_name=decision.name,
                    # 保存完整的模型原始消息
                    raw_message=decision.raw_message
                )
            )
            # ==================================================
            # 第九步：执行本地工具
            # ==================================================

            print(f"正在执行本地工具：{decision.name}")

            # 真正执行 Python 函数
            check_timeout()
            result = tool(**arguments)
            check_timeout()

            # 检查工具结果是否符合 Tool 接口约定
            if not isinstance(result, str):
                raise TypeError(
                    "工具执行结果必须为字符串"
                )

            print("工具执行成功")
            # ==================================================
            # 第十步：将工具执行结果写回上下文
            # ==================================================

            history.append(
                Message(
                    role="tool",
                    # 本地工具执行结果
                    text=result,
                    # 必须使用模型之前返回的调用 ID
                    call_id=decision.call_id,
                    # 工具名称
                    tool_name=decision.name
                )
            )
            # ==================================================
            # 第十一步：进入下一轮循环
            # ==================================================

            # 下一轮 model.decide() 将会收到：
            # 1. 用户问题
            # 2. 模型工具调用请求
            # 3. 本地工具执行结果
            continue

    raise RuntimeError("未在指定步数内完成任务")


def run_from_config(prompt: str, *, config_path: str | Path | None = None,
                    session_id: str | None = None, max_steps: int | None = None) -> str:
    """每次启动只解析一次配置。显式传入的轮数优先于配置。"""
    from agent_core.models.factory import create_model
    from agent_core.tools.bootstrap import create_default_registry

    settings = load_settings(config_path)
    steps = settings.agent.max_steps if max_steps is None else max_steps
    if type(steps) is not int or steps <= 0:
        raise ValueError("max_steps 必须是正整数")
    if session_id is not None and not session_id.strip():
        raise ValueError("会话 ID 不能为空")
    registry = create_default_registry()
    model = create_model(registry, settings.model)

    def execute(session: Session) -> str:
        return run(prompt, model, registry.tools(), max_steps=steps,
                   timeout=settings.agent.timeout, session=session)

    # memory 模式不打开文件；关闭自动保存时仍可读取指定的已有会话。
    config = settings.session
    needs_read = session_id is not None and config.database.exists()
    if config.storage == "memory" or (not config.auto_save and not needs_read):
        return execute(InMemorySession(session_id))

    with SQLiteSessionStore(config.database) as store:
        session = store.load(session_id) if session_id is not None else None
        if session is None:
            session = InMemorySession(session_id)
        answer = execute(session)
        # 只有完整的一轮问答才会写入，失败时保留上次成功快照。
        if config.auto_save:
            store.save(session)
        return answer


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="按配置选择模型并运行 Agent")
    parser.add_argument("prompt", nargs="?", default="磁盘还剩多少")
    parser.add_argument("--config", help="指定 application.toml 文件路径")
    # 684da436-21b1-4ed2-826c-7deb29e4fdc9
    parser.add_argument("--session-id", help="指定会话 ID，复用同一个 ID 继续对话",default="684da436-21b1-4ed2-826c-7deb29e4fdc9")
    args = parser.parse_args()
    sid = args.session_id if args.session_id is not None else str(uuid4())
    # sid = "684da436-21b1-4ed2-826c-7deb29e4fdc9"
    print("会话 ID：", sid)
    print(run_from_config(args.prompt, config_path=args.config, session_id=sid))
