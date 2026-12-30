"""练习 08。用可控的只读检索循环对照固定两步流程，比较收益与额外成本。"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from agent_harness_sdk.contracts import Invocation

from .models import Answer, Hits, Query
from .pipeline import Answerer
from .retrieval import Retriever


@dataclass(frozen=True)
class Search:
    text: str = field(repr=False)  # 模型仅能建议查询文本，不能指定租户、权限、索引或脚本。


@dataclass(frozen=True)
class Finish:
    """请求根据积累的证据回答。引用和权限仍由统一的 Answerer 校验。"""


@dataclass(frozen=True)
class Observation:
    search: Search
    hits: Hits


class Planner(Protocol):
    def decide(self, query: Query, history: tuple[Observation, ...], *,
               call: Invocation) -> Search | Finish:
        """把供应商输出解析为有限动作，拒绝未知工具。每次决策拥有独立调用号。"""
        ...


@dataclass(frozen=True)
class AgenticRag:
    planner: Planner
    retriever: Retriever
    answerer: Answerer
    top_k: int
    max_searches: int
    timeout_ms: int
    new_call: Callable[[str, int], Invocation]  # 传入 trace_id 和剩余毫秒，生成本次调用。
    clock_ms: Callable[[], int]               # 单调时钟，便于测试耗时与中断。

    def ask(self, query: Query) -> Answer:
        """08 每轮最多增加一次只读搜索。遇到 Finish、重复问题或次数上限即停止规划。

        只允许改变查询文本，沿用原权限与快照。证据按 chunk_id 去重并限制总量。
        保留最终回答的时间，期限用完抛 TimeoutError。没有证据直接拒答。
        不得在达到上限后继续无条件请求模型，每次决策与回答分别登记成本。
        """
        raise NotImplementedError("08 有界 Agentic RAG")
