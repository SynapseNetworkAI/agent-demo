"""适配器工厂只接收解析后的模型配置，不读取文件。"""

from agent_core.config import ModelConfig
from agent_core.contracts import Model
from agent_core.tools.registry import ToolRegistry


def create_model(registry: ToolRegistry, config: ModelConfig) -> Model:
    """仅导入被选中的供应商。"""
    if config.provider == "deepseek":
        from .deepseek import DeepSeekModel

        return DeepSeekModel(config, registry)
    if config.provider == "openai":
        from .openai_adapter import OpenAIModel

        return OpenAIModel(config, registry)
    raise ValueError(f"未知模型供应商：{config.provider}")
