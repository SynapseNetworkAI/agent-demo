"""不可变的配置对象，避免运行过程中意外修改配置。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


# frozen=True 禁止在配置对象创建后重新给字段赋值。
@dataclass(frozen=True)
class AgentConfig:
    """对应 [agent]，控制一次用户提问触发的整个执行循环。"""

    # 每调用一次 model.decide 消耗一步，本地工具执行不单独计步。
    max_steps: int

    # 整个任务的时间预算（秒）。引擎在同步调用前后检查，无法中途打断阻塞操作。
    timeout: float

    # 同时执行的工具数量上限。当前引擎串行执行，配置只允许填 1。
    max_parallel_tools: int


@dataclass(frozen=True)
class ModelConfig:
    """合并 [model] 公共参数和选中的供应商配置，如 [model.deepseek]。"""

    # 模型工厂根据供应商名称选择适配器，目前支持 deepseek 和 openai。
    provider: str

    # 单次 SDK 请求的超时设置（秒）。一次 Agent 任务可能发起多次请求。
    timeout: float

    # 可重试请求的额外尝试次数。设为 0 时只发起首次请求。
    max_retries: int

    # 发给供应商的具体模型 ID，例如 deepseek-flash。
    model: str

    # SDK 发送请求的服务地址，只应配置可信的 API 端点。
    base_url: str

    # 存放密钥的环境变量名，例如 DEEPSEEK_API_KEY。密钥由适配器读取。
    api_key_env: str

    # 单次模型生成的 Token 上限。过小可能截断回答或工具参数。
    max_tokens: int

    # 采样温度，配置范围为 0 到 2。生效时，较低的值通常使输出更集中。
    temperature: float

    # DeepSeek 思考模式。当前配置要求混用内置搜索和本地工具时开启。
    thinking: bool = False

    # 是否向 DeepSeek 声明内置联网搜索工具，实际是否搜索由模型决定。
    web_search: bool = False

    # 本地分词器文件的绝对路径。未配置时仍可正常请求模型。
    tokenizer_path: Path | None = None

    @property
    def identity(self) -> str:
        """为摘要等派生数据提供稳定标识，避免不同供应商的同名模型共用记录。"""
        return f"{self.provider}:{self.model}"


@dataclass(frozen=True)
class SessionConfig:
    """对应 [session]，控制会话历史的存储和恢复。"""

    # sqlite 可跨进程恢复会话，memory 只在本次运行中保留历史。
    storage: str

    # SQLite 数据库路径。加载器将相对路径按项目根目录解析为绝对路径。
    database: Path

    # SQLite 模式下，成功获得最终回答后自动保存新增消息。关闭后仍可读取已有会话。
    auto_save: bool


@dataclass(frozen=True)
class ContextConfig:
    """上下文策略的配置。旧配置文件省略 [context] 时保持原有窗口和预算。"""

    strategy: Literal["sliding_window", "summary"] = "sliding_window"
    token_budget: int = 1024
    summary_cap: int = 192
    summary_input_budget: int = 4096

    def __post_init__(self) -> None:
        # Literal 只供类型检查器使用，读取 TOML 时还要验证实际值。
        if self.strategy not in ("sliding_window", "summary"):
            raise ValueError("context.strategy 仅支持 sliding_window 或 summary")
        for name in ("token_budget", "summary_cap", "summary_input_budget"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"context.{name} 必须是正整数")
        if self.strategy == "summary" and self.summary_cap >= self.token_budget:
            raise ValueError("context.summary_cap 必须小于 context.token_budget，给当前问题留出空间")


@dataclass(frozen=True)
class Settings:
    """load_settings() 返回的统一配置入口，启动时按模块传递配置。"""

    agent: AgentConfig      # 引擎使用，例如 settings.agent.max_steps
    model: ModelConfig      # 模型工厂和适配器使用，例如 settings.model.provider
    session: SessionConfig  # 会话存储使用，例如 settings.session.database
    context: ContextConfig = ContextConfig()  # 上下文管理器使用
