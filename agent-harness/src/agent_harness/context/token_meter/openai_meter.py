from functools import cached_property

import tiktoken

from agent_harness.context.token_meter.base import ChatTokenMeter


class OpenAITokenMeter(ChatTokenMeter):
    """根据 model.openai.model 选择编码，无需创建 OpenAI 客户端。"""

    def __init__(self, model: str) -> None:
        # 工厂传入模型名，例如 gpt-4o-mini。初始化时不下载词表。
        self.model = model

    @cached_property
    def encoding(self) -> tiktoken.Encoding:
        """首次访问 self.encoding 时选择词表，后续访问复用同一个编码器。"""
        try:
            return tiktoken.encoding_for_model(self.model)
        except KeyError as exc:
            # 未知模型无法确定词表，明确报错，避免用其他模型的编码误算。
            raise ValueError(f"tiktoken 无法识别 OpenAI 模型 {self.model}") from exc

    def text_tokens(self, text: str) -> int:
        """计算单段文本。父类的 count 和 count_payload 最终也会调用此方法。"""
        if not text:
            return 0

        # 把输入中形似特殊标记的字符串当作普通文本。返回值是 Token ID 列表。
        token_ids = self.encoding.encode_ordinary(text)
        return len(token_ids)


if __name__ == "__main__":
    from agent_harness.contracts import Message
    from agent_harness.tools.bootstrap import create_default_registry

    # 单独演示 OpenAI 计量，无需切换项目的默认供应商，也不会调用模型。
    meter = OpenAITokenMeter("gpt-4o-mini")
    question = "磁盘还剩多少"
    messages = (Message("user", question),)
    tools = create_default_registry().schemas()

    print("编码名称", meter.encoding.name)
    print("问题正文 Token", meter.text_tokens(question))
    print("消息列表 Token 估算", meter.count(messages))
    print("工具定义 Token 估算", meter.count_payload(tools))
