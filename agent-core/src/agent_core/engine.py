import json
from collections.abc import Mapping
from pathlib import Path
from time import monotonic
from uuid import uuid4

from agent_core.config import load_settings
from agent_core.context.manager import ContextManager
from agent_core.contracts import Model, Tool, Message, Answer, Call
from agent_core.models.deepseek import DeepSeekModel
from agent_core.session import Session, SessionManager


# tools 按名称登记本次可用的工具。星号后的 max_steps 只能按关键字传入。
def run(prompt: str, model: Model, tools: Mapping[str, Tool], *, max_steps: int = 8,
        timeout: float | None = None, session: Session | None = None,
        context_manager: ContextManager | None = None, token_budget: int | None = None) -> str:
    """执行一次独立任务，返回最终文本。实现步骤见 docs/architecture.md。"""
    if (context_manager is None) != (token_budget is None):
        raise ValueError("context_manager 和 token_budget 必须同时提供")
    if token_budget is not None and token_budget <= 0:
        raise ValueError("token_budget 必须大于零")

    # 同步调用无法在中途强制取消，返回后检查时间，再决定是否继续。
    deadline = monotonic() + timeout if timeout is not None else None

    def check_timeout() -> None:
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError("任务超过 agent.timeout 时间预算")

    # 直接调用 run 时可以省略会话，此时只在当前任务内保留消息。
    history = session if session is not None else SessionManager.new()
    # 一次 run 对应一次用户提问。在循环外生成一次，后续每次模型决策都沿用这个 ID。
    turn_id = str(uuid4())
    history.append(Message("user", prompt, turn_id=turn_id))
    executed_call_ids = {m.call_id for m in history.snapshot() if m.role == "tool"}

    for step in range(max_steps):
        check_timeout()

        # 上下文管理器只选择本轮输入，工具请求和结果仍追加到原始会话。
        if context_manager is not None and token_budget is not None:
            request_history = context_manager.build(history, token_budget=token_budget)
            check_timeout()
        else:
            request_history = history.snapshot()

        print("完整历史消息数量：", history.message_count)
        print("实际发送消息数量：", len(request_history))
        print("Token 预算：", token_budget)
        print("发送的轮次：", [m.turn_id for m in request_history])

        decision = model.decide(request_history)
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
                    turn_id=turn_id,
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
                    raw_message=decision.raw_message,
                    # 同一轮可以调用多个工具，每次调用有独立的 call_id。
                    turn_id=turn_id,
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
                    tool_name=decision.name,
                    turn_id=turn_id,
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
    registry = create_default_registry()
    model = create_model(registry, settings.model)

    # 默认不启用上下文裁剪
    manager = None
    budget = None

    # 当前先接入 DeepSeek
    if isinstance(model, DeepSeekModel) and model.meter is not None:
        # 复用模型已经初始化好的分词器
        manager = ContextManager(model.meter)

        # 暂时使用固定的消息输入预算，方便测试
        budget = 1024

    # 会话的创建、恢复、成功后保存和连接释放都交给会话模块。
    sessions = SessionManager(settings.session)
    with sessions.open(session_id) as session:
        return run(prompt, model, registry.tools(), max_steps=steps,
                   timeout=settings.agent.timeout, session=session,
        # 注入上下文管理器
        context_manager=manager,
        # 注入消息 Token 预算
        token_budget=budget,)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="按配置选择模型并运行 Agent")
    parser.add_argument("prompt", nargs="?", default="我叫什么")
    parser.add_argument("--config", help="指定 application.toml 文件路径")
    # 684da436-21b1-4ed2-826c-7deb29e4fdc9
    parser.add_argument("--session-id", help="指定会话 ID，复用同一个 ID 继续对话",
                        default="684da436-21b1-4ed2-826c-7deb29e4fdc9")
    args = parser.parse_args()
    sid = args.session_id if args.session_id is not None else str(uuid4())
    # sid = "684da436-21b1-4ed2-826c-7deb29e4fdc9"
    print("会话 ID：", sid)
    print(run_from_config(args.prompt, config_path=args.config, session_id=sid))
