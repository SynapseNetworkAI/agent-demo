"""每次提问组装一个运行上下文，区分问题追踪号与每次真实模型调用的编号。"""

import json
import os
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from time import monotonic_ns
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

if TYPE_CHECKING:
    import httpx

from agent_harness_sdk.contracts import Completion, Invocation
from agent_harness_sdk.metering import CostCalculator, UsageBatch, UsageConflict, UsageRecorder
from agent_harness_sdk.metering.catalog import load_catalog
from agent_harness_sdk.providers.text import ChatModel, ChatSettings
from agent_harness_sdk.registry import HarnessRegistry
from agent_harness_sdk.telemetry import generate_metered

from .agentic import AgenticRag, Planner
from .bootstrap import build_two_step
from .lab import Settings, read_settings
from .pipeline import TwoStepRag
from .retrieval import Retriever


@dataclass(frozen=True)
class ExperimentWriter:
    """仅适用于单次文本 POST 的最终回执。工作流的多批合并仍由它自己的 SQLite 实现。"""

    directory: Path
    trace_id: str

    def save(self, batch: UsageBatch) -> int:
        # 实验目录不保留问题、回答或密钥。文件名只能来自本应用生成的调用编号。
        name = str(UUID(batch.invocation_id))
        data = json.dumps({"trace_id": self.trace_id, **asdict(batch)}, sort_keys=True,
                          ensure_ascii=False, indent=2) + "\n"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.directory / f"{name}.json"
        # 同目录完成写入后才原子发布。两个线程同时回放时，只有第一份能创建目标名。
        with tempfile.NamedTemporaryFile(dir=self.directory, mode="w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(stream.name, target)
            except FileExistsError:
                if target.is_symlink() or target.read_text(encoding="utf-8") != data:
                    raise UsageConflict("同一调用编号出现不一致的用量或费用") from None
                return 0
        return len(batch.records)


@dataclass(frozen=True)
class RagRuntime:
    settings: Settings
    trace_id: str
    registry: HarnessRegistry
    usage: UsageRecorder

    def new_call(self, trace_id: str, remaining_ms: int) -> Invocation:
        """可注入 AgenticRag.new_call。改写、规划、回答分别计量，共享同一问题编号。"""
        if trace_id != self.trace_id:
            raise ValueError("不能混用其他问题的追踪号")
        if remaining_ms <= 0:
            raise TimeoutError("问题已超过处理时限")
        return Invocation(trace_id=trace_id, invocation_id=str(uuid4()), profile=self.settings.profile,
                          timeout_ms=min(remaining_ms, self.settings.timeout_ms))

    def generate(self, *, instruction: str, content: str, remaining_ms: int | None = None) -> Completion:
        """供问题改写、规划或单次联调使用。业务算法决定指令、证据与回答的校验规则。"""
        budget = self.settings.timeout_ms if remaining_ms is None else remaining_ms
        call = self.new_call(self.trace_id, budget)
        return self.generate_for(call, instruction=instruction, content=content)

    def generate_for(self, call: Invocation, *, instruction: str, content: str) -> Completion:
        """规划器已经拿到本次调用编号，沿用它发送并记账，不能再调用 new_call 分配第二个号。"""
        if call.trace_id != self.trace_id or call.profile != self.settings.profile:
            raise ValueError("调用不属于当前问题或指定的文本配置")
        if not 0 < call.timeout_ms <= self.settings.timeout_ms:
            raise ValueError("调用时间必须在配置预算内")
        return generate_metered(self.registry.text(call.profile), call, instruction=instruction,
                                content=content, usage=self.usage)

    def two_step(self, retriever: Retriever) -> TwoStepRag:
        """注入自己实现的检索器，复用同一份配置、计价与记录出口。"""
        return build_two_step(self.settings, harness=self.registry, retriever=retriever, usage=self.usage)

    def agentic(self, retriever: Retriever, planner: Planner, *,
                clock_ms: Callable[[], int] | None = None) -> AgenticRag:
        """共享固定流程的检索器、回答器和费用出口。循环与动作解析保留给练习 08。

        注入的 planner.decide 可以调用本运行时的 generate_for(call, ...)，
        仅返回 Search 或 Finish。规划器不能更改检索权限或启动具备写权限的开发 Agent。
        """
        fixed = self.two_step(retriever)
        return AgenticRag(
            planner=planner, retriever=fixed.retriever, answerer=fixed.answerer,
            top_k=fixed.top_k, max_searches=self.settings.max_searches,
            timeout_ms=self.settings.timeout_ms, new_call=self.new_call,
            clock_ms=clock_ms if clock_ms is not None else _clock_ms,
        )


def _clock_ms() -> int:
    """预算使用单调时钟，不受系统校时影响。"""
    return monotonic_ns() // 1_000_000


def build_runtime(root: Path, *, trace_id: str | None = None,
                  transport: "httpx.BaseTransport | None" = None) -> RagRuntime:
    """不读 Workflow 配置、任务库或评测答案。构造时不启动会话、不联网、不写文件。"""
    with (root / "config/application.toml").open("rb") as stream:
        data = tomllib.load(stream, parse_float=Decimal)
    settings = read_settings(data, root=root)
    trace = trace_id or str(uuid4())
    factories = {}
    for name, values in data["harness"]["text"].items():
        config = ChatSettings(profile=name, **values)
        factories[name] = partial(ChatModel, config, transport=transport)
    registry = HarnessRegistry(text=factories, agents={})
    registry.text(settings.profile)  # 启动时检查已选能力，不能回退到会话型开发 Agent。
    usage = UsageRecorder(calculator=CostCalculator(catalog=load_catalog(data.get("metering", {}))),
                          store=ExperimentWriter(root / "data" / "usage", trace))
    return RagRuntime(settings, trace, registry, usage)
