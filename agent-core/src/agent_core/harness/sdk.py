"""一次调用完成一轮对话。只依赖引擎侧的类型，调用方无需传入工单或步骤对象。"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..config import Settings
from ..contracts import Model
from ..session import Session
from ..tools.bootstrap import create_default_registry
from ..tools.registry import ToolRegistry


@dataclass(frozen=True, slots=True, kw_only=True)
class HarnessResult:
    """本轮结果快照。仅包含对话事实，代码提交、验收与任务状态归调用方管理。"""

    session_id: str  # 会话标识。对同一任务继续提问时沿用，例如 s17。
    turn_id: str  # 引擎写入本轮所有消息的真实编号。一次提问中多次工具调用仍共用它。
    answer: str  # engine.run 最终返回的原文。即使内容提到某个 SHA，也不能证明提交存在。


class Harness(Protocol):
    """自研 SDK 的同步接口。只要 run 签名和语义一致，就可以作为调用方的依赖。"""

    def run(self, prompt: str, *, session_id: str, workspace: Path | None = None) -> HarnessResult:
        """处理一次提问。prompt 是完整输入，session_id 由调用方指定，修复时可以复用。

        workspace 预留给受控的工作区工具。None 表示本轮没有绑定项目目录。
        模型、工具或持久化失败时向调用方传播异常，避免把部分结果当成已完成轮次。
        """
        ...


@dataclass(frozen=True, kw_only=True)
class AgentHarness:
    """本地 SDK 的手写入口。按 Harness 的签名实现 run，无需显式继承 Protocol。

    构造时只准备依赖。每次 run 单独打开并释放会话与上下文，避免共享上次调用的
    可变消息。先写 _turn_id，再写 run，最后接入工作流。练习见 tests/harness。
    """

    settings: Settings  # 入口已经解析好的配置，包括模型、步数、超时和会话保存策略。
    # 每个实例单独创建工具表。模型看到的工具定义与引擎执行的函数必须来自同一张表。
    registry: ToolRegistry = field(default_factory=create_default_registry)
    # 允许测试注入离线模型。为 None 时，等收到请求再按配置选择模型，空队列无需密钥。
    model: Model | None = None

    @staticmethod
    def _turn_id(session: Session, *, start: int) -> str:
        """从本次追加的完整消息中取出真实轮次号，异常片段抛出 ValueError。

        start 是调用引擎前的消息条数，也就是第一条新增消息的下标。这里只读会话，
        不生成 UUID，不调用模型，也不写库。先运行 tests.harness.harness_lab.TurnIdTests。
        """
        # 1. 用 session.snapshot(start) 跳过已有消息。不要从裁剪后的模型输入反推轮次。
        #    例如旧问答占 [0, 2)，本次问题、工具请求、工具结果、最终回答占 [2, 6)。
        # 2. 先检查新增片段非空，再读取第一条消息的 turn_id。缺少编号时拒绝该片段。
        # 3. 复用 session/store.py 的 validate_turn(turn_id, messages) 校验整段新增消息。
        #    它会核对首尾角色、工具请求与结果、轮次号一致性。通过后返回原编号。
        raise NotImplementedError("练习 E1：从新增消息识别完整轮次")

    def run(self, prompt: str, *, session_id: str, workspace: Path | None = None) -> HarnessResult:
        """调用已有 Agent Loop 一次，返回本轮对话结果。练习见 harness_lab.HarnessRunTests。

        SQLite 开启 auto_save 时，保存成功后才交回结果。内存模式或关闭自动保存时，
        turn_id 仅标识本次产生的消息，不能据此假定下次能从数据库恢复它。
        """
        # 1. 准备模型。优先使用 self.model。未注入时参考 models/factory.py 中的
        #    create_model(self.registry, self.settings.model)，用局部变量保存本次选择。
        #    workspace 目前仅预留。引擎没有这个参数，默认工具也不读写项目文件。
        #    将来由受控工具绑定目录，不拼进 prompt，也不要改变整个进程的工作目录。

        # 2. 用 self.settings.session 构造 SessionManager。先进入 sessions.open(session_id)，
        #    再进入 ContextManager.open(model, self.settings)。两个上下文按相反顺序退出。
        #    可对照 engine.run_from_config 的装配顺序。这里需要拿到实际会话和本轮起点。

        # 3. 在 with 内记下 start = session.message_count，再调用一次 engine.run。
        #    前三个参数依次为 prompt、model、self.registry.tools()，后者是可执行函数映射。
        #    max_steps、timeout 取自 self.settings.agent，session 和 context_manager 用刚打开的对象。
        #    引擎负责追加 user、生成 turn_id、循环处理 Call 以及返回最终字符串。这里无需再循环。

        # 4. 在 with 内保留回答，调用 _turn_id(session, start=start) 核对新增消息。
        #    若引擎或校验失败，保留原异常退出，让 SessionManager 跳过这次自动保存。

        # 5. 正常退出 with 后才按字段名组装 HarnessResult。保存失败也要传播异常。
        #    会话编号和轮次编号用途不同，连续两次调用可以同属 s17，分别生成 t1、t2。
        raise NotImplementedError("练习 E2：装配会话和上下文，调用引擎并返回本轮结果")
