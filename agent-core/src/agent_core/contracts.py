"""引擎与外部适配器之间的同步接口。"""
from dataclasses import dataclass
from typing import Literal, Protocol


# 冻结消息字段，避免后续轮次意外改写已有历史。
@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant", "tool"]
    # 普通消息存正文，工具调用请求存原始 JSON，工具响应存执行结果。
    text: str
    # 请求和响应共用同一个调用 ID，普通对话可省略这两个字段。
    call_id: str | None = None
    tool_name: str | None = None
    # 工具调用的原始助手消息，用于下一轮恢复模型所需的扩展字段。
    raw_message: str | None = None
    # 同一次用户提问产生的所有消息共用一个 turn_id。独立的系统提示等可不属于任何轮次。
    # 这是本地会话元数据，不加入模型请求，也不替代配对工具请求和结果的 call_id。
    turn_id: str | None = None


# 模型提出调用请求，实际执行由引擎负责。
@dataclass(frozen=True)
class Call:
    call_id: str
    name: str
    # 保留原始参数，交给引擎解析，再由具体工具校验字段。
    arguments_json: str
    # 工具调用的原始助手消息，用于下一轮恢复模型所需的扩展字段。
    raw_message: str | None = None


# 收到最终答案后，引擎结束循环。
@dataclass(frozen=True)
class Answer:
    text: str
    # 续聊时恢复最终回答携带的供应商扩展字段。
    raw_message: str | None = None


# Protocol 描述需要实现的方法，适配器无需显式继承 Model。
class Model(Protocol):
    # 每轮读取一份历史快照，只返回一次工具请求或最终答案。
    def decide(self, history: tuple[Message, ...]) -> Call | Answer: ...


class Tool(Protocol):
    # 普通函数也能充当工具，参数按名称传入，结果以文本写回历史。
    def __call__(self, **arguments: object) -> str: ...


