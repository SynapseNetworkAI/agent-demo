"""不可变的配置对象，避免运行过程中意外修改配置。"""

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

DEFAULT_CONTEXT_WINDOW = 10_000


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

    # 本地使用的输入和输出总窗口。未配置时采用小窗口，便于在本地观察裁剪。
    context_window: int = DEFAULT_CONTEXT_WINDOW

    def __post_init__(self) -> None:
        if type(self.context_window) is not int or self.context_window <= self.max_tokens:
            raise ValueError("model.context_window 必须是大于 max_tokens 的整数")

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
    """策略配置只描述比例和摘要上限，具体 Token 数由选中的模型决定。"""

    strategy: Literal["sliding_window", "summary"] = "sliding_window"
    threshold_ratio: float = 0.8
    retain_ratio: float = 0.2
    summary_cap: int = 192

    def __post_init__(self) -> None:
        # Literal 只供类型检查器使用，读取 TOML 时还要验证实际值。
        if self.strategy not in ("sliding_window", "summary"):
            raise ValueError("context.strategy 仅支持 sliding_window 或 summary")
        # 拒绝布尔值、字符串、NaN 和无穷大。允许保留比例为 0。
        if type(self.threshold_ratio) not in (float, int) or not 0 < self.threshold_ratio <= 1:
            raise ValueError("context.threshold_ratio 必须在 (0, 1] 内")
        if type(self.retain_ratio) not in (float, int) or not 0 <= self.retain_ratio < self.threshold_ratio:
            raise ValueError("context.retain_ratio 必须非负且小于 threshold_ratio")
        if type(self.summary_cap) is not int or self.summary_cap <= 0:
            raise ValueError("context.summary_cap 必须是正整数")


@dataclass(frozen=True)
class Settings:
    """load_settings() 返回的统一配置入口，启动时按模块传递配置。"""

    agent: AgentConfig      # 引擎使用，例如 settings.agent.max_steps
    model: ModelConfig      # 模型工厂和适配器使用，例如 settings.model.provider
    session: SessionConfig  # 会话存储使用，例如 settings.session.database
    context: ContextConfig = ContextConfig()  # 上下文管理器使用

    def __post_init__(self) -> None:
        # 大输出预留可能让实际阈值低于按比例算出的值，最终还需校验一次。
        if self.retain_tokens >= self.threshold_tokens:
            raise ValueError("context.retain_ratio 过大或窗口不足，保留目标必须小于实际触发阈值")
        if self.context.strategy == "summary" and self.context.summary_cap >= self.threshold_tokens:
            raise ValueError("context.summary_cap 必须小于实际触发阈值")

    # 配置对象不可变。同一份配置首次访问时计算，之后的策略初始化直接复用。
    # __post_init__ 校验时已经读取前两项，摘要输入上限只在需要时计算。
    @cached_property
    def threshold_tokens(self) -> int:
        """对话输入的触发阈值，包含消息和工具定义。输出上限只在这里考虑一次。"""
        window = self.model.context_window
        return min(int(window * self.context.threshold_ratio), window - self.model.max_tokens)

    @cached_property
    def retain_tokens(self) -> int:
        """保留比例以总窗口为基数，按完整轮次切分后实际数量可能更少。"""
        return int(self.model.context_window * self.context.retain_ratio)

    @cached_property
    def summary_input_budget(self) -> int:
        """摘要是独立的无工具请求，只为它自己的输出留出空间。"""
        return self.model.context_window - self.context.summary_cap
