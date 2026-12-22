"""计量器与模型共用 model.provider，避免两处配置选中不同的供应商。"""

from agent_core.config import ModelConfig, get_settings

from .token_meter import TokenMeter


def create_token_meter(config: ModelConfig | None = None) -> TokenMeter:
    """独立使用时读取缓存的默认配置，模型适配器传入本次使用的配置。"""
    if config is None:
        config = get_settings().model

    # 只导入选中的实现。显式传入的配置不能回退到另一份 TOML 的分词器。
    if config.provider == "deepseek":
        if config.tokenizer_path is None:
            raise ValueError("请配置 model.deepseek.tokenizer_path")
        from .DeepSeekTokenMeter import DeepSeekTokenMeter

        return DeepSeekTokenMeter(config.tokenizer_path)

    if config.provider == "openai":
        from .OpenAITokenMeter import OpenAITokenMeter

        return OpenAITokenMeter(config.model)

    raise ValueError(f"没有匹配的 Token 计量器，未知模型供应商 {config.provider}")
