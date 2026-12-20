import json
from collections.abc import Mapping

from agent_core.contracts import Model, Tool, Message, Answer, Call


# tools 按名称登记本次可用的工具。星号后的 max_steps 只能按关键字传入。
def run(prompt: str, model: Model, tools: Mapping[str, Tool], *, max_steps: int = 8) -> str:
    """执行一次独立任务，返回最终文本。实现步骤见 docs/architecture.md。"""

    history = [Message("user", prompt)]
    executed_call_ids: set[str] = set()
    for step in range(max_steps):
        decision = model.decide(tuple(history))

        if not isinstance(decision, (Call, Answer)):
            raise TypeError(f"未知的模型决策类型：{type(decision)}")

        if isinstance(decision, Answer):
            # 保存模型最终回答
            history.append(
                Message(
                    role="assistant",
                    text=decision.text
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
            result = tool(**arguments)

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


if __name__ == "__main__":
    from agent_core.models.deepseek import DeepSeekModel
    from agent_core.tools.bootstrap import create_default_registry

    # 创建实例，调用 decide 时 Python 会自动传入 self。
    model = DeepSeekModel()
    registry = create_default_registry()
    print(run("磁盘还剩多少", model, registry.tools(), max_steps=8))
