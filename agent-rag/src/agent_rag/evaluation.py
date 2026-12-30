"""练习 06。金标准只供离线评测使用，不能拼进索引、问题或生成提示词。"""

from dataclasses import dataclass, field

from .models import Answer, Hits, Scope


@dataclass(frozen=True)
class Example:
    case_id: str
    scope: Scope
    question: str = field(repr=False)
    answerable: bool
    evidence: frozenset[str]  # doc_id#section，多个章节去重，避免按切片次数奖励同一证据。
    expected: str = field(repr=False)  # 给人工复核的参考答案，不能要求逐字相同。


@dataclass(frozen=True)
class RetrievalScore:
    recall: float
    reciprocal_rank: float


def retrieval_score(case: Example, hits: Hits, *, k: int) -> RetrievalScore | None:
    """06A 前 k 片中命中几个不同标准章节？第一个正确片排第几？

    可回答题无命中时两项均为 0。无答案题返回 None，单独计算拒答表现。
    """
    raise NotImplementedError("06A Recall@K 和倒数排名")


def valid_citations(answer: Answer, evidence: Hits) -> bool:
    """06B 先做结构校验。回答至少引用一个候选，拒答不能附带引用。

    这里验证编号可回查。原文是否真正支持回答中的每条事实还需人工或独立评审。
    """
    raise NotImplementedError("06B 引用检查")
