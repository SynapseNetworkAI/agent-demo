"""引擎与外部适配器之间的同步接口。"""
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    # 上下文模块也要导入 Message。仅在类型检查时导入计量器协议，避免循环导入。
    from .context.token_meter import TokenMeter


# 冻结消息字段，避免后续轮次意外改写已有历史。
# 写入 messages 时，session_id 由会话提供，position 由仓储按追加顺序分配。
@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant", "tool"]  # 依次表示系统指令、提问、助手输出和工具结果。
    # 普通消息存正文，工具调用请求存原始 JSON，工具响应存执行结果。
    text: str
    call_id: str | None = None  # 一次工具请求和结果共用的编号，普通问答为空。
    tool_name: str | None = None  # 工具在注册表中的名称，工具请求和结果应相同，普通问答为空。
    # 模型返回的原始助手消息，供适配器回放扩展字段。无此数据时留空。
    raw_message: str | None = None
    # 同一次用户提问产生的所有消息共用一个 turn_id。独立的系统提示等可不属于任何轮次。
    # 这是本地会话元数据，不加入模型请求，也不替代配对工具请求和结果的 call_id。
    turn_id: str | None = None


# History 是消息元组的类型别名。摘要模块和会话模块都使用它表示按时间排列的快照。
# 元组中可以有任意条 Message。具体范围由调用方说明，例如完整历史或新移出的问答。
History = tuple[Message, ...]


# 模型提出调用请求，实际执行由引擎负责。
@dataclass(frozen=True)
class Call:
    call_id: str  # 本次工具调用的编号，写入请求和结果两条 Message 的 call_id。
    name: str  # 对应工具注册名，存入消息时映射到 Message.tool_name。
    # 保留原始参数，交给引擎解析，再由具体工具校验字段。
    arguments_json: str
    # 工具调用的原始助手消息，用于下一轮恢复模型所需的扩展字段。
    raw_message: str | None = None


# 收到最终答案后，引擎结束循环。
@dataclass(frozen=True)
class Answer:
    text: str  # 引擎返回给调用方的正文，同时写入本轮最后一条助手消息。
    # 续聊时恢复最终回答携带的供应商扩展字段。
    raw_message: str | None = None


# Protocol 描述需要实现的方法，适配器无需显式继承 Model。
class Model(Protocol):
    """引擎和上下文管理器共同使用的模型接口，具体适配器由模型工厂选择。"""

    # 同一模型实例复用同一个计量器。没有本地计量能力时显式返回 None。
    meter: "TokenMeter | None"

    def request_tools(self) -> list[dict[str, object]]:
        """返回本次对话请求要声明的工具，供上下文计量和模型发送共用。"""
        ...

    # 每轮读取一份历史快照，只返回一次工具请求或最终答案。
    def decide(self, history: History) -> Call | Answer: ...

    def generate_text(self, messages: History, *, max_tokens: int) -> str:
        """发起一次纯文本请求，禁用本地工具和服务端工具，不进入 Agent 循环。

        调用方指定本次输出上限。适配器负责检查结束原因，拒绝截断、工具请求和空正文。
        """
        ...


class Tool(Protocol):
    # 普通函数也能充当工具，参数按名称传入，结果以文本写回历史。
    def __call__(self, **arguments: object) -> str: ...


