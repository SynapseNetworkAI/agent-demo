"""练习 03 和 05。先用小数据全量算相似度，再用同一协议接入向量库。"""

import math
from dataclasses import dataclass
from typing import Protocol

from .ingestion import Embedder
from .models import Chunk, Hits, Query, Scope, Vector


class Retriever(Protocol):
    def search(self, query: Query, *, k: int) -> Hits:
        """只在当前快照、租户和授权组里取前 k 条。相关性递减，同分按 chunk_id 排序。"""
        ...


def _unit(values: Vector) -> Vector:
    """校验一个向量，再把它缩放为长度 1 的单位向量。"""
    if not values:
        raise ValueError("向量不能为空")
    if not all(math.isfinite(x) for x in values):
        raise ValueError("向量不能包含 NaN 或无穷大")

    # 先按最大绝对值缩放，避免极大或极小的分量直接平方时溢出或下溢。
    # 例如 (3, 4) 变为 (0.75, 1)，方向不变。若最大绝对值为 0，则没有方向。
    scale = max(abs(x) for x in values)
    if scale == 0:
        raise ValueError("零向量没有方向")
    scaled = tuple(x / scale for x in values)
    length = math.hypot(*scaled)  # 用全部分量计算模长。
    return tuple(x / length for x in scaled)


def cosine(left: Vector, right: Vector) -> float:
    """03A 计算两个向量的余弦相似度。调用方负责核对向量空间。"""
    if len(left) != len(right):
        raise ValueError("向量维度不一致")

    # 左右分别除以各自的模长后，点积就等于余弦。x、y 只代表当前维度的分量。
    a, b = _unit(left), _unit(right)
    score = math.fsum(x * y for x, y in zip(a, b, strict=True))
    # 浮点舍入可能让同向或反向向量的得分略微越界。
    return max(-1.0, min(1.0, score))


@dataclass(frozen=True)
class MemoryIndex:
    """03B 只读的内存索引。一次构造代表一份已经发布的快照。

    建库时把每个 Chunk 和它的文档向量配成一行。提问时复用这份数据，
    每次按调用者的 Scope 取可读行。这里不加载模型，也不负责相似度排序。
    练习路线见 docs/memory-index-dense-retriever.md。
    """

    snapshot: str  # 整份语料快照的编号，例如 lab-v1，区别于单篇 Source.version。
    space_id: str  # 建库时使用的编码规则标识。两个模型即使都是 512 维也可能无法比较。
    rows: tuple[tuple[Chunk, Vector], ...]  # 外层是全部记录，内层是一个切片及其向量。

    def visible(self, scope: Scope) -> tuple[tuple[Chunk, Vector], ...]:
        """返回本次请求有权检索的完整记录，保持原有顺序和切片、向量的对应关系。

        scope 来自请求身份。每个切片的租户和可读组记录在 chunk.source 上。
        两个条件都要满足。同组不同租户、同租户不同组都不可见。
        public 也是显式授予的组，空组集合没有任何权限。

        手写时先想清楚三件事：
        1. 一行包含哪些对象？读取授权信息只需要其中哪个对象？
        2. 遇到不可读行，后面是否还可能有符合条件的行？
        3. 结果要保留整行。没有可读行时返回空元组，不要改写共享的 rows，
           否则下一位拥有不同权限的用户可能再也检索不到自己的资料。

        验收入口为 tests.retrieval_lab.MemoryIndexTests。
        """
        raise NotImplementedError("03B 授权候选集")


@dataclass(frozen=True)
class DenseRetriever:
    """03C 用问题向量对当前用户可读的切片做精确检索。只返回命中，不生成答案。"""

    embedder: Embedder  # 外部注入，线上复用 BGE，单元测试用已知向量代替模型。
    index: MemoryIndex  # 同一份索引可服务多个用户，每次查询都要重新判断范围。

    def search(self, query: Query, *, k: int) -> Hits:
        """返回最多 k 条命中。Hits 是由 Hit 对象组成的元组，每条保留原切片和余弦分数。

        建议按下面的次序设置断点，逐步完成练习。

        1. 先检查请求。k 必须是正整数，True 不能当作 1。问题指定的快照必须
           对应当前索引，编码器的 space_id 必须与建库时一致。非法请求在编码前
           抛 ValueError，避免混用新旧语料或不同模型的向量。
        2. 让 visible 按本次 query.scope 取候选。没有可见资料时直接返回空元组，
           节省一次问题编码。禁止先对全库截取前 k 条再删除未授权结果。
        3. 把 query.text 作为只含一条原始问题的批次，以查询模式编码一次。
           查询指令由编码器添加。返回的批次应恰好包含一个向量，数量异常报错。
        4. 对每条可见记录使用已有的 cosine。Hit 在 models.py 中定义，写到这里时
           记得导入。保留原始分数和切片，向量异常应暴露，不能伪装成未命中。
        5. 得分高的在前，同分按 chunk_id 升序。确定顺序后才取前 k 条。
           可见行不足 k 条就全部返回，不补位、不按分数正负擅自删掉候选。

        先运行 tests.retrieval_lab.DenseRetrieverTests，再运行原有的
        RetrievalTests.test_authorize_before_top_k 检查两个组件的协作。
        """
        raise NotImplementedError("03C 向量检索")


@dataclass(frozen=True)
class KeywordRetriever:
    index: MemoryIndex

    def search(self, query: Query, *, k: int) -> Hits:
        """05A 先在有权读取的文本上做关键词匹配，再换 BM25。记录中文分词策略。"""
        raise NotImplementedError("05A 关键词检索")


def reciprocal_rank_fusion(rankings: tuple[Hits, ...], *, rrf_k: int) -> Hits:
    """05B 根据从 1 起算的名次融合，同一片在每一路最多贡献一次，保留不同路的贡献。

    返回全体去重结果，同分按 chunk_id 升序。最后截断由 HybridRetriever 完成。
    """
    raise NotImplementedError("05B RRF")


class Reranker(Protocol):
    def rank(self, query: Query, candidates: Hits) -> Hits:
        """仅重排已授权的候选，不能额外引入新文档。"""
        ...


@dataclass(frozen=True)
class HybridRetriever:
    dense: Retriever
    keyword: Retriever
    candidates: int
    rrf_k: int
    reranker: Reranker | None = None

    def search(self, query: Query, *, k: int) -> Hits:
        """05C 两路传递相同查询和权限，取足候选后融合、可选重排、截断到 k。"""
        raise NotImplementedError("05C 混合检索")
