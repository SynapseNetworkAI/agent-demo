"""适配器工厂只接收解析后的模型配置，不读取文件。"""

from agent_harness.config import ModelConfig
from agent_harness.contracts import Model
from agent_harness.tools.registry import ToolRegistry


def create_model(registry: ToolRegistry, config: ModelConfig) -> Model:
    """按配置创建一个遵守 Model 协议的实例，供对话、计量和摘要共同使用。

    只导入选中的适配器。引擎和上下文策略拿到实例后，无需再判断供应商。
    """
    if config.provider == "deepseek":
        from .deepseek import DeepSeekModel

        return DeepSeekModel(config, registry)
    if config.provider == "openai":
        from .openai_adapter import OpenAIModel

        return OpenAIModel(config, registry)
    raise ValueError(f"未知模型供应商：{config.provider}")
