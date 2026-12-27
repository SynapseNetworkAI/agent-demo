"""解析 TOML 并在创建客户端或数据库前校验配置。"""

import math
import os
import tomllib
from pathlib import Path
from typing import TypeVar, cast

from .settings import DEFAULT_CONTEXT_WINDOW, AgentConfig, ContextConfig, ModelConfig, SessionConfig, Settings

# T 把 field() 的参数类型和返回类型关联起来。
# 例如 field("agent.max_steps", int) 的返回类型会被推断为 int。
T = TypeVar("T")

# __file__ 指向当前 loader.py。resolve() 得到绝对路径后，逐级取父目录：
# parents[0] 是 config，依次往上是 agent_harness、src、agent-harness 项目根目录。
PROJECT_ROOT = Path(__file__).resolve().parents[3]
# 这里只拼接文件路径。导入模块时不会打开配置文件，调用 load_settings() 才读取。
DEFAULT_CONFIG = PROJECT_ROOT / "config/application.toml"


def load_settings(path: str | Path | None = None) -> Settings:
    """一次读取引擎、模型、会话和上下文配置。自定义文件沿用同一格式。"""
    # 第 1 步：确定这次要读取的配置文件。
    # 先看显式 path，再看 AGENT_HARNESS_CONFIG，最后回到本项目 config/application.toml。
    # 显式路径支持用 ~ 表示用户主目录；相对路径从启动程序时的工作目录解析。
    # 指定文件会独立加载，不会与默认文件合并。
    source = Path(path or os.environ.get("AGENT_HARNESS_CONFIG", DEFAULT_CONFIG)).expanduser().resolve()
    # tomllib.load() 要求以二进制模式读取。退出 with 后文件自动关闭。
    # 文件不存在会抛出 FileNotFoundError，TOML 语法错误会抛出 TOMLDecodeError。
    # 独立部署时从 config/ 的上级目录解析路径，保持与 Workflow 的规则一致。
    base = source.parents[1] if source.parent.name == "config" else PROJECT_ROOT
    with source.open("rb") as file:
        # TOML 表会变成嵌套字典。例如 [model.deepseek] 下的 model
        # 可以通过 data["model"]["deepseek"]["model"] 读取。
        data = tomllib.load(file)

    # 第 2 步：定义两个内部函数，统一处理字段读取和校验。
    # 它们可以直接访问本次加载的 data。定义时不会执行，后面构造配置对象时才调用。
    def field(key: str, kind: type[T]) -> T:
        # 每次查询都从字典根节点开始。逐层查找时，value 会从字典变成最终字段值。
        value: object = data
        # 例如 "model.deepseek.max_tokens" 会拆成 "model"、"deepseek"、"max_tokens"。
        # 任何一级缺失，或中间节点不是字典，都用完整的 key 提示出错位置。
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                raise ValueError(f"缺少配置项 {key}")
            value = value[part]

        # 浮点配置允许写整数，例如 timeout = 60 会转换为 60.0。
        # math.isfinite 排除无穷大和 NaN，避免它们绕过后面的范围检查。
        if kind is float:
            if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value):
                # float() 真正转换数值；cast() 只向类型检查器说明返回值符合 T。
                return cast(T, float(value))
        # 其他类型要求精确匹配。Python 中 bool 是 int 的子类，
        # 用 type(value) is kind 可以拒绝 max_steps = true 这样的配置。
        elif type(value) is kind:
            if kind is not str:
                return cast(T, value)
            # 字符串先去掉首尾空白，空字符串和纯空格都会落到下面的异常分支。
            if isinstance(value, str) and value.strip():
                return cast(T, value.strip())
        raise ValueError(f"配置项 {key} 必须是有效的 {kind.__name__}")

    # 步数、并发数和生成上限都要求正整数，先用 field 检查类型，再检查取值。
    # max_retries 允许设为 0，因此后面单独校验。
    def positive(key: str) -> int:
        value = field(key, int)
        if value <= 0:
            raise ValueError(f"{key} 必须大于 0")
        return value

    # 第 3 步：将 [agent] 转为 AgentConfig，供引擎控制整个任务。
    # 例如 max_steps = 8 经 positive 校验后，可通过 settings.agent.max_steps 访问。
    agent = AgentConfig(
        max_steps=positive("agent.max_steps"),
        timeout=field("agent.timeout", float),
        max_parallel_tools=positive("agent.max_parallel_tools"),
    )
    # 正整数只是格式要求。当前引擎每轮只能处理一个工具，因此这里只接受 1。
    if agent.max_parallel_tools != 1:
        raise ValueError("当前只支持串行调用，agent.max_parallel_tools 必须为 1")

    # 第 4 步：先读 [model] 中的供应商名称，再选择对应的配置段。
    # 这里只检查选中的供应商，未选中的供应商可以暂时不配置。
    provider = field("model.provider", str)
    if provider not in ("deepseek", "openai"):
        raise ValueError("model.provider 仅支持 deepseek 或 openai")
    # 例如 provider 为 deepseek 时，prefix + "model" 就是 "model.deepseek.model"。
    prefix = f"model.{provider}."
    # 旧配置可以省略分词器。只解析路径，创建计量器时再加载文件。
    tokenizer_path = None
    section = data["model"].get(provider)
    if not isinstance(section, dict):
        raise ValueError(f"缺少模型配置表 [model.{provider}]")
    if provider == "deepseek" and "tokenizer_path" in section:
        path_value = Path(field(prefix + "tokenizer_path", str)).expanduser()
        tokenizer_path = (base / path_value).resolve()

    # 把公共参数和供应商专用参数放进同一个对象，交给模型工厂。
    model = ModelConfig(
        provider=provider,
        # 这里是单次 SDK 请求超时；agent.timeout 控制整个任务的时间预算。
        timeout=field("model.timeout", float),
        max_retries=field("model.max_retries", int),
        model=field(prefix + "model", str),
        base_url=field(prefix + "base_url", str),
        # 这里只读取环境变量名，真正的密钥由适配器创建客户端时获取。
        api_key_env=field(prefix + "api_key_env", str),
        max_tokens=positive(prefix + "max_tokens"),
        temperature=field(prefix + "temperature", float),
        # 利用 and 的短路规则：选择 OpenAI 时左侧为 False，右侧的 field 不执行。
        # 因此无需在 [model.openai] 中填写 DeepSeek 专用的这两个开关。
        thinking=provider == "deepseek" and field(prefix + "thinking", bool),
        web_search=provider == "deepseek" and field(prefix + "web_search", bool),
        tokenizer_path=tokenizer_path,
        context_window=positive(prefix + "context_window") if "context_window" in section else DEFAULT_CONTEXT_WINDOW,
    )

    # 第 5 步：校验数值范围和字段之间的约束，避免启动后才发现配置不兼容。
    if agent.timeout <= 0 or model.timeout <= 0:
        raise ValueError("agent.timeout 和 model.timeout 必须大于 0")
    if model.max_retries < 0:
        raise ValueError("model.max_retries 不能为负数")
    if not 0 <= model.temperature <= 2:
        raise ValueError(f"{prefix}temperature 必须在 0 到 2 之间")
    # 当前应用同时声明本地函数。启用 DeepSeek 内置搜索时，混合调用需要思考模式。
    if model.web_search and not model.thinking:
        raise ValueError("混用搜索和本地工具时，model.deepseek.thinking 必须开启")

    # 第 6 步：读取 [session]。这里只准备存储参数，数据库由引擎按需打开。
    # 当前两种模式都会读取 database 和 auto_save，memory 模式不会写入数据库。
    storage = field("session.storage", str)
    if storage not in ("sqlite", "memory"):
        raise ValueError("session.storage 仅支持 sqlite 或 memory")
    # 绝对路径保留原位置，普通相对路径不受 PyCharm 工作目录影响。
    database = Path(field("session.database", str)).expanduser()
    # 例如 data/sessions.sqlite3 会定位到 agent-harness/ 下的 data/sessions.sqlite3。
    # 若通过环境变量指定其它 config/ 目录，相对路径随配置包一起移动。
    session = SessionConfig(storage, (base / database).resolve(),
                            field("session.auto_save", bool))

    # 第 7 步：上下文配置可省略。只用本次文件和 ContextConfig 的默认值。
    options = data.get("context", {})
    if not isinstance(options, dict):
        raise ValueError("context 必须是 TOML 配置表")
    if "token_budget" in options or "summary_input_budget" in options:
        raise ValueError(
            "请移除 [context] 中的 token_budget 和 summary_input_budget，"
            "改用模型的 context_window 及 context.threshold_ratio、retain_ratio、summary_cap"
        )
    try:
        context = ContextConfig(**options)
    except TypeError as exc:
        raise ValueError(f"无法识别 [context] 中的配置项：{exc}") from exc
    return Settings(agent, model, session, context)
