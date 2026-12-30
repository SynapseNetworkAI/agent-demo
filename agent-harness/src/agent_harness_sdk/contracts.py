"""两个应用共享的调用边界。这里只定义供应商适配器需遵守的语义。"""

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from .metering import UsageBatch


@dataclass(frozen=True, slots=True, kw_only=True)
class Invocation:
    """应用创建调用编号，适配器负责将它传递给用量回执和诊断事件。"""

    trace_id: str       # 关联一次用户请求或工作流的多个调用。
    invocation_id: str  # 一次真实调用一个编号。重放旧凭据不生成新编号。
    profile: str        # 受信配置名。具体模型和凭据由应用装配，不能从用户文本读取。
    timeout_ms: int     # 本次允许的最长耗时，不能超过业务剩余期限。


@dataclass(frozen=True, slots=True, kw_only=True)
class Completion:
    """保留供应商实际使用的模型。内容不进入对象的默认打印结果。"""

    text: str = field(repr=False)
    model: str
    usage: UsageBatch | None  # None 代表缺证据。已确认无用量才可给显式空批次。


class TextModel(Protocol):
    """无工具的文本生成能力，供固定检索问答使用。"""

    def health_check(self) -> "Probe":
        """仅检查配置和模型列表，不消费业务 Token。"""
        ...

    def generate(self, call: Invocation, *, instruction: str, content: str) -> Completion:
        """指令与不可信数据分开。只发起一次生成，失败不得隐式改换供应商。"""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentResult(Completion):
    """一次 Agent 运行可产生多次模型请求。业务是否通过验收由调用方决定。"""

    external_session_id: str  # 用于恢复本供应商的会话，与业务 session_id 分开。
    external_turn_id: str | None  # 仅记录供应商确实提供的编号。
    external_turn: int | None = None  # 只返回会话内序号的 SDK 不生成虚假的全局轮次 ID。


class PermissionMode(StrEnum):
    """由应用装配时设置，禁止从问题或模型返回值中读取。"""

    READ_ONLY = "read-only"
    WORKSPACE_WRITE = "workspace-write"


@dataclass(frozen=True, slots=True)
class SessionScope:
    """应用为每次调用提供隔离标识和可选工作目录，供应商不认识任务实体。"""

    namespace: str
    workspace: Path | None = None


@dataclass(frozen=True, slots=True)
class Probe:
    healthy: bool
    message: str
    retryable: bool = False
    probe_trace: str = field(default="", repr=False, compare=False)


class AgentSession(Protocol):
    """把创建会话与发送业务输入分离，为调用方保留登记、检查租约的时机。"""

    @property
    def external_session_id(self) -> str:
        """会话开启后返回真实编号。恢复时需与请求的编号一致。"""
        ...

    def run(self, call: Invocation, *, prompt: str) -> AgentResult:
        """发送一次业务输入。中断要保留已观测的用量，执行结果不明时禁止偷偷重发。"""
        ...


class AgentClient(Protocol):
    """会话型 SDK 接口。由装配层绑定工作区、权限、工具白名单与模型参数。"""

    @property
    def profile(self) -> str: ...

    @property
    def timeout_ms(self) -> int: ...

    def initialize(self, *, separate_from: Path | None = None) -> None:
        """静态验证运行时。持久化适配器可要求其数据库与业务库隔离。"""
        ...

    def health_check(self) -> Probe:
        """只读探测，不创建真实会话，不发送付费业务输入。"""
        ...

    def validate_input(self, prompt: str) -> None:
        """尽早阻止空输入或供应商特有的控制指令。"""
        ...

    def open(self, *, scope: SessionScope,
             external_session_id: str | None) -> AbstractContextManager[AgentSession]:
        """None 表示新建，给了编号只能恢复对应会话。退出 with 时释放运行时资源。"""
        ...


class Harness(Protocol):
    """按能力路由。未注册或能力不符时明确报错，不用高权限 Agent 代替文本模型。"""

    def text(self, profile: str) -> TextModel:
        """为固定问答或受控决策选择无副作用的文本接口。"""
        ...

    def agent(self, profile: str) -> AgentClient:
        """为需要 SDK 自身循环的业务选择会话接口。"""
        ...
