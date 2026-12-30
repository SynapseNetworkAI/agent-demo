"""练习 03、05。用可手算的向量和排名代替外部服务。"""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from agent_rag.ingestion import Embedder
from agent_rag.lab import load_lab
from agent_rag.models import Chunk, Hit, Query, Scope
from agent_rag.retrieval import DenseRetriever, MemoryIndex, cosine, reciprocal_rank_fusion

LAB = load_lab(Path(__file__).resolve().parents[1])
PUBLIC = Scope("lab", frozenset({"public"}))
A = Chunk("a", LAB.sources[0], "候选与领取", 0, 2, "领取")
B = Chunk("b", LAB.sources[1], "到期", 0, 2, "到期")


# 03B 和 03C 共用同一张手算表。先放私有行，并刻意让 b 排在 a 前面。
# 用 (1, 0) 查询时，两条不可见记录得分最高，公开行 b、a 的分数分别为 0.6、0.8。
OPS = Scope("lab", frozenset({"public", "ops"}))
PRIVATE = replace(A, chunk_id="ops", source=replace(A.source, group="ops"))
OTHER = replace(A, chunk_id="other", source=replace(A.source, tenant="another"))
ROWS = (
    (PRIVATE, (1., 0.)),
    (B, (3., 4.)),
    (OTHER, (1., 0.)),
    (A, (4., 3.)),
)


class MemoryIndexTests(unittest.TestCase):
    """03B 只验证可见范围，不创建编码器，也不依赖 search。"""

    def setUp(self):
        self.index = MemoryIndex("v1", "space", ROWS)

    def test_public_keeps_pairs_in_source_order(self):
        """公开用户只能读同租户的公开行。过滤后仍按 b、a 排列，向量不能与切片错位。"""
        self.assertEqual(self.index.visible(PUBLIC), ((B, (3., 4.)), (A, (4., 3.))))

    def test_multiple_groups_do_not_cross_tenants(self):
        """同时拥有 public 和 ops 可以读两组，仍然不能看到另一个租户的 public。"""
        self.assertEqual(self.index.visible(OPS), (ROWS[0], ROWS[1], ROWS[3]))
        another = Scope("another", frozenset({"public"}))
        self.assertEqual(self.index.visible(another), (ROWS[2],))

    def test_public_is_not_implicitly_granted(self):
        """只授予 ops 时不能顺带读取 public。没有任何授权组时应返回空元组。"""
        only_ops = Scope("lab", frozenset({"ops"}))
        self.assertEqual(self.index.visible(only_ops), (ROWS[0],))
        self.assertEqual(self.index.visible(Scope("lab", frozenset())), ())

    def test_empty_or_unrelated_index(self):
        """空快照或整份快照都属于其他租户时，没有可供打分的记录。"""
        self.assertEqual(replace(self.index, rows=()).visible(PUBLIC), ())
        self.assertEqual(self.index.visible(Scope("unknown", OPS.groups)), ())

    def test_switching_identity_does_not_change_snapshot(self):
        """模拟共享索引先后服务两位用户。不能就地删行，也不能泄漏上次授权的结果。"""
        public_rows = self.index.visible(PUBLIC)
        self.assertIn(ROWS[0], self.index.visible(OPS))
        self.assertEqual(self.index.visible(PUBLIC), public_rows)
        self.assertNotIn(ROWS[0], public_rows)
        self.assertEqual(self.index.rows, ROWS)


class DenseRetrieverTests(unittest.TestCase):
    """03C 用固定的查询向量验证检索，真实运行 MemoryIndex.visible 和 cosine。"""

    def setUp(self):
        # encode 的返回值是一个批次。最外层只有一条，里面才是二维向量。
        self.encoder = Mock(spec=Embedder, space_id="space")
        self.encoder.encode.return_value = ((1., 0.),)
        self.query = Query("trace-1", "谁可以领取任务？", PUBLIC, "v1")
        self.index = MemoryIndex("v1", "space", ROWS)
        self.retriever = DenseRetriever(self.encoder, self.index)

    def test_one_query_encoding_and_exact_scores(self):
        """只编码一次原始问题，不重复编码文档。结果按余弦降序，保留原切片和精确分数。"""
        hits = self.retriever.search(self.query, k=2)
        self.encoder.encode.assert_called_once_with((self.query.text,), is_query=True)
        self.assertIsInstance(hits, tuple)
        self.assertEqual([hit.chunk for hit in hits], [A, B])
        for hit, expected in zip(hits, (0.8, 0.6), strict=True):
            self.assertIsInstance(hit, Hit)
            self.assertAlmostEqual(hit.score, expected)

    def test_k_one_still_scores_all_and_only_visible_rows(self):
        """k=1 仍应算完两条公开记录。越权行不可参与打分，首条公开行也未必最佳。"""
        with patch("agent_rag.retrieval.cosine", wraps=cosine) as score:
            hits = self.retriever.search(self.query, k=1)
        self.assertEqual(score.call_count, 2)
        self.assertEqual([hit.chunk for hit in hits], [A])

    def test_ties_use_chunk_id_before_truncation(self):
        """b 先入库且向量更长，但两个向量方向相同。平分时 a 应赢得最后一个名额。"""
        index = replace(self.index, rows=((B, (10., 0.)), (A, (1., 0.))))
        hits = DenseRetriever(self.encoder, index).search(self.query, k=1)
        self.assertEqual(hits, (Hit(A, 1.),))

    def test_large_k_keeps_all_scores_without_padding(self):
        """只有两条可见记录时 k=5 最多返回两条。零分和负分仍是合法余弦值。"""
        index = replace(self.index, rows=((A, (-1., 0.)), (B, (0., 1.))))
        hits = DenseRetriever(self.encoder, index).search(self.query, k=5)
        self.assertEqual(hits, (Hit(B, 0.), Hit(A, -1.)))

    def test_no_visible_rows_skips_encoding(self):
        """有数据但无权访问时，直接返回空元组，不消耗一次查询编码。"""
        hidden = replace(self.query, scope=Scope("lab", frozenset()))
        self.assertEqual(self.retriever.search(hidden, k=3), ())
        self.encoder.encode.assert_not_called()

    def test_invalid_k_before_encoding(self):
        """零、负数、小数和布尔值不能作为返回条数，避免 Python 将 True 当作整数 1。"""
        for k in (0, -1, 1.5, True):
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.retriever.search(self.query, k=k)
        self.encoder.encode.assert_not_called()

    def test_stale_snapshot_before_encoding(self):
        """不能用新索引回答绑定旧快照的问题，即使模型版本相同。"""
        with self.assertRaises(ValueError):
            self.retriever.search(replace(self.query, snapshot="v0"), k=1)
        self.encoder.encode.assert_not_called()

    def test_different_space_before_encoding(self):
        """换了向量空间，维度碰巧相同也不能混排。即使索引为空也应先报告配置错误。"""
        index = replace(self.index, space_id="another-space")
        for rows in (ROWS, ()):
            with self.subTest(count=len(rows)), self.assertRaises(ValueError):
                DenseRetriever(self.encoder, replace(index, rows=rows)).search(self.query, k=1)
        self.encoder.encode.assert_not_called()

    def test_encoder_must_return_one_vector(self):
        """一个问题对应一个向量。缺结果或多结果都应暴露，不能默认取第一个。"""
        for batch in ((), ((1., 0.), (0., 1.))):
            self.encoder.encode.return_value = batch
            with self.subTest(count=len(batch)), self.assertRaises(ValueError):
                self.retriever.search(self.query, k=1)

    def test_corrupt_visible_vector_is_not_a_miss(self):
        """即使已有满分候选，后面的坏向量也不能被当成零分或悄悄跳过。"""
        for bad in ((1.,), (0., 0.), (float("nan"), 1.)):
            index = replace(self.index, rows=((A, (1., 0.)), (B, bad)))
            with self.subTest(vector=bad), self.assertRaises(ValueError):
                DenseRetriever(self.encoder, index).search(self.query, k=1)


class RetrievalTests(unittest.TestCase):
    def test_cosine(self):
        """方向相同、垂直、相反分别得到 1、0、-1。"""
        for vector, score in [((5., 0.), 1.), ((0., 2.), 0.), ((-2., 0.), -1.)]:
            self.assertAlmostEqual(cosine((1., 0.), vector), score)
        for invalid in [(), (1.,), (0., 0.), (float("nan"), 1.)]:
            with self.assertRaises(ValueError):
                cosine((1., 0.), invalid)

    def test_cosine_uses_all_dimensions(self):
        """两个分量都影响得分。交换查询和文档或放大文档向量，方向关系不变。"""
        # 点积为 24，两边模长均为 5。若只保留右向量最后一项的平方会算错。
        left, right = (3., 4.), (4., 3.)
        self.assertAlmostEqual(cosine(left, right), 0.96)
        self.assertAlmostEqual(cosine(right, left), 0.96)
        self.assertAlmostEqual(cosine(left, (40., 30.)), 0.96)

    def test_cosine_rejects_invalid_input_on_either_side(self):
        """查询与文档都要校验。无方向和非有限的向量不能参与检索排名。"""
        valid = (1., 0.)
        with self.assertRaises(ValueError):
            cosine((), ())
        for invalid in [(), (1.,), (0., 0.), (1., float("nan")),
                        (float("inf"), 1.), (1., -float("inf"))]:
            for left, right in [(invalid, valid), (valid, invalid)]:
                with self.subTest(left=left, right=right):
                    with self.assertRaises(ValueError):
                        cosine(left, right)

    def test_cosine_extreme_magnitudes(self):
        """同向向量即使数值量级悬殊，也不应因平方溢出或下溢丢失方向。"""
        large, small = (1e308, 1e308), (1e-308, 1e-308)
        self.assertAlmostEqual(cosine(large, small), 1.)
        self.assertAlmostEqual(cosine(large, (1e308, -1e308)), 0.)

    def test_authorize_before_top_k(self):
        """两条最相似的记录都不能查看，公开候选应顺延进入 Top-1。"""
        private = replace(A, chunk_id="ops", source=replace(A.source, group="ops"))
        other = replace(A, chunk_id="other", source=replace(A.source, tenant="another"))
        index = MemoryIndex("v1", "space", ((private, (1., 0.)), (other, (1., 0.)), (B, (1., 1.))))
        self.assertEqual(index.visible(PUBLIC), ((B, (1., 1.)),))
        encoder = Mock(space_id="space")
        encoder.encode.return_value = ((1., 0.),)
        retriever = DenseRetriever(encoder, index)
        query = Query("t", "到期", PUBLIC, "v1")
        self.assertEqual([h.chunk.chunk_id for h in retriever.search(query, k=1)], ["b"])
        with self.assertRaises(ValueError):
            retriever.search(replace(query, snapshot="old"), k=1)

    def test_rrf(self):
        """B 在两路都有排名，A 的原始分数即使很大也不应压过 B。"""
        ranks = ((Hit(A, 1000), Hit(B, 1)), (Hit(B, 0.1),))
        result = reciprocal_rank_fusion(ranks, rrf_k=60)
        self.assertEqual([h.chunk.chunk_id for h in result], ["b", "a"])
        self.assertAlmostEqual(result[0].score, 1 / 62 + 1 / 61)
