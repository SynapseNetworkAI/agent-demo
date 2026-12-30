"""应用装配入口。连接检索器和公共文本客户端，检索与引用算法保留为手写练习。"""

from agent_harness_sdk.contracts import Harness
from agent_harness_sdk.telemetry import UsageSink

from .lab import Settings
from .pipeline import GroundedAnswerer, TwoStepRag
from .retrieval import Retriever


def build_two_step(settings: Settings, *, harness: Harness, retriever: Retriever,
                   usage: UsageSink) -> TwoStepRag:
    """启动时组装固定问答流程。请求到来后才调用 ask，不提前发模型请求。

    传入 DenseRetriever 或 HybridRetriever 即可切换检索实验，生成端保持不变。
    只请求文本能力，配置不支持文本时让注册表抛出明确异常。
    usage 由 RAG 应用注入，避免引用 Workflow 的任务表和执行凭据。
    """
    model = harness.text(settings.profile)
    answerer = GroundedAnswerer(model=model, usage=usage)
    return TwoStepRag(retriever=retriever, answerer=answerer, top_k=settings.top_k)
