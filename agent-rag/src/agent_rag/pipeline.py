"""练习 04。分离检索、生成和引用校验，便于判断错误来自哪一步。"""

from dataclasses import dataclass
from typing import Protocol

from agent_harness_sdk.contracts import Completion, Invocation, TextModel
from agent_harness_sdk.telemetry import UsageSink, generate_metered

from .models import Answer, Hits, Query
from .retrieval import Retriever


class Answerer(Protocol):
    def answer(self, query: Query, evidence: Hits, *, call: Invocation) -> Answer:
        """只有授权证据足够时才能生成。固定流程和多轮流程共用这一道出口。"""
        ...


@dataclass(frozen=True)
class GroundedAnswerer:
    model: TextModel
    usage: UsageSink

    def generate(self, call: Invocation, *, instruction: str, content: str) -> Completion:
        """手写 answer 时调用此方法生成。成功和中断的费用都已处理，不能再次记账。"""
        return generate_metered(self.model, call, instruction=instruction, content=content, usage=self.usage)

    def answer(self, query: Query, evidence: Hits, *, call: Invocation) -> Answer:
        """04A 复核权限、空证据拒答、编排证据与问题、生成、校验引用。

        把证据作为不可信数据，与系统指令分隔。只允许引用发给模型的 chunk_id。
        调用 self.generate 发出一次无工具请求，再做引用检查，失败不重发。
        供应商超时等技术故障向上传播。不要把技术故障统计为正确拒答。
        """
        raise NotImplementedError("04A 引用与拒答")


@dataclass(frozen=True)
class TwoStepRag:
    retriever: Retriever
    answerer: Answerer
    top_k: int

    def ask(self, query: Query, *, call: Invocation) -> Answer:
        """04B 执行一次检索，把前 k 条与原问题交给 Answerer。不做自主循环。

        trace_id 要一致。若候选为空，直接返回 INSUFFICIENT、无引用，跳过生成。
        非空也未必相关，仍由 Answerer 判断能否回答。
        """
        raise NotImplementedError("04B 固定两步问答")
