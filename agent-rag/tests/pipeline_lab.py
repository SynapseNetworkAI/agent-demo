"""练习 04、06、08。用交互次数验证流程，用人工标注验证指标。"""

import unittest
from unittest.mock import Mock

from agent_harness_sdk.contracts import Invocation
from agent_rag.agentic import AgenticRag, Search
from agent_rag.evaluation import Example, retrieval_score, valid_citations
from agent_rag.models import Answer, Hit, Outcome, Query
from agent_rag.pipeline import TwoStepRag
from tests.retrieval_lab import A, B, PUBLIC

QUERY = Query("t", "领取和到期", PUBLIC, "v1")
CALL = Invocation(trace_id="t", invocation_id="i", profile="read", timeout_ms=1000)


class PipelineTests(unittest.TestCase):
    def test_empty_evidence_skips_generation(self):
        """空证据直接拒答，不能花费生成费用，也不能伪造引用。"""
        search, answerer = Mock(), Mock()
        search.search.return_value = ()
        result = TwoStepRag(search, answerer, 3).ask(QUERY, call=CALL)
        search.search.assert_called_once_with(QUERY, k=3)
        answerer.answer.assert_not_called()
        self.assertEqual((result.outcome, result.citations), (Outcome.INSUFFICIENT, ()))

    def test_pass_authorized_evidence(self):
        """固定问答只检索一次，生成器接收同一请求的候选与调用凭据。"""
        search, answerer = Mock(), Mock()
        hits = (Hit(A, 0.8),)
        search.search.return_value = hits
        result = TwoStepRag(search, answerer, 2).ask(QUERY, call=CALL)
        answerer.answer.assert_called_once_with(QUERY, hits, call=CALL)
        self.assertIs(result, answerer.answer.return_value)

    def test_scores(self):
        """重复命中同一标准章节不增加召回，首个命中位于第 2 名。"""
        case = Example("one", PUBLIC, "测试", True, frozenset({"lease#到期", "billing#价格"}), "参考")
        score = retrieval_score(case, (Hit(A, 1), Hit(B, 0.8), Hit(B, 0.7)), k=3)
        self.assertEqual((score.recall, score.reciprocal_rank), (0.5, 0.5))
        negative = Example("two", PUBLIC, "无答案", False, frozenset(), "证据不足")
        self.assertIsNone(retrieval_score(negative, (), k=3))

    def test_unknown_citation(self):
        """即使回答碰巧正确，引用不在证据中也要拦截。"""
        hits = (Hit(A, 0.9),)
        self.assertFalse(valid_citations(Answer(Outcome.ANSWERED, "领取", ("b",)), hits))
        self.assertTrue(valid_citations(Answer(Outcome.ANSWERED, "领取", ("a",)), hits))

    def test_bounded_agent(self):
        """规划器总想搜索时，仍要按次数收敛，保留原权限和快照。"""
        planner, search, answerer = Mock(), Mock(), Mock()
        planner.decide.side_effect = [Search("租约"), Search("执行凭据")]
        search.search.return_value = ()
        ids = iter(["i1", "i2"])
        def new_call(trace_id, remaining):
            return Invocation(trace_id=trace_id, invocation_id=next(ids), profile="read",
                              timeout_ms=remaining)

        agent = AgenticRag(planner, search, answerer, 3, 2, 1000, new_call, lambda: 0)
        result = agent.ask(QUERY)
        self.assertEqual(search.search.call_count, 2)
        for call in search.search.call_args_list:
            self.assertEqual(call.args[0].scope, QUERY.scope)
            self.assertEqual(call.args[0].snapshot, QUERY.snapshot)
        self.assertEqual(result.outcome, Outcome.INSUFFICIENT)
        answerer.answer.assert_not_called()
