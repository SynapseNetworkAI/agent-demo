"""OpenAI 适配器练习入口。文件名避免与第三方 openai 包重名。"""

from agent_harness.config import ModelConfig
from agent_harness.context.token_meter import create_token_meter
from agent_harness.contracts import Answer, Call, History, Model
from agent_harness.tools.registry import ToolRegistry


class OpenAIModel(Model):
    """与 DeepSeekModel 共享引擎协议，供应商请求细节留在本类中。"""

    def __init__(self, config: ModelConfig, registry: ToolRegistry) -> None:
        if config.provider != "openai":
            raise ValueError("当前配置未选择 OpenAI，请通过 engine 启动")
        self.config = config
        self.model_name = config.model
        self.meter = create_token_meter(config)
        self.registry = registry

    def request_tools(self) -> list[dict[str, object]]:
        """对话请求声明的本地工具。手写 decide 时也复用这个方法。"""
        return [dict(schema) for schema in self.registry.schemas()]

    def generate_text(self, messages: History, *, max_tokens: int) -> str:
        """手写练习。复用对话客户端发送纯文本请求，按 max_tokens 限制输出。

        不发送工具定义。检查结束原因、工具调用和空正文，只返回完整文本。
        摘要提示词和材料已由 ContextCompressor 准备好。
        """
        raise NotImplementedError("请在 OpenAIModel.generate_text 中实现纯文本调用")

    def decide(self, history: History) -> Call | Answer:
        """读取历史，返回一个本地工具请求或最终答案。"""
        # 1. 从 self.config.api_key_env 指定的环境变量 初始化客户端，使用 self.model_name。
        # 2. 转换完整历史和 self.request_tools()，保留工具调用与结果的关联。
        # 3. 发起请求，将响应转换为 Call 或 Answer，明确处理异常和截断。
        # 本地工具由 engine.run 统一执行，适配器只负责模型通信。
        raise NotImplementedError("请在 OpenAIModel.decide 中实现 OpenAI 调用")
