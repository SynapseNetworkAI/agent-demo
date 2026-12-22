"""OpenAI 适配器练习入口。文件名避免与第三方 openai 包重名。"""

from agent_core.config import ModelConfig
from agent_core.context.token_meter import create_token_meter
from agent_core.contracts import Answer, Call, Message, Model
from agent_core.tools.registry import ToolRegistry


class OpenAIModel(Model):
    """与 DeepSeekModel 共享引擎协议，供应商请求细节留在本类中。"""

    def __init__(self, config: ModelConfig, registry: ToolRegistry) -> None:
        self.config = config
        self.model_name = config.model
        self.meter = create_token_meter(config)
        self.registry = registry

    def decide(self, history: tuple[Message, ...]) -> Call | Answer:
        """读取历史，返回一个本地工具请求或最终答案。"""
        # 1. 从 self.config.api_key_env 指定的环境变量 初始化客户端，使用 self.model_name。
        # 2. 转换完整历史和 self.registry.schemas()，保留工具调用与结果的关联。
        # 3. 发起请求，将响应转换为 Call 或 Answer，明确处理异常和截断。
        # 本地工具由 engine.run 统一执行，适配器只负责模型通信。
        raise NotImplementedError("请在 OpenAIModel.decide 中实现 OpenAI 调用")
