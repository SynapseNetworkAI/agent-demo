"""只验证已经实现的装配与数据，不用假问答替代尚未编写的检索算法。"""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copytree
from unittest.mock import Mock

from agent_harness_sdk.contracts import Completion, Invocation
from agent_harness_sdk.metering import Granularity, UsageBatch
from agent_harness_sdk.registry import HarnessRegistry
from agent_rag.bootstrap import build_two_step
from agent_rag.lab import load_lab
from agent_rag.models import Query

ROOT = Path(__file__).resolve().parents[1]


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.lab = load_lab(ROOT)

    def test_starter_set(self):
        """首批问题覆盖两种文件格式、多证据题和至少五道应拒答题。"""
        self.assertGreaterEqual(len(self.lab.sources), 5)
        self.assertTrue({".md", ".txt"} <= {s.path.suffix for s in self.lab.sources})
        self.assertGreaterEqual(len(self.lab.examples), 20)
        self.assertGreaterEqual(sum(not x.answerable for x in self.lab.examples), 5)
        self.assertTrue(any(len(x.evidence) > 1 for x in self.lab.examples))

    def test_identical_question_different_scope(self):
        """同一个问题需要因权限返回不同结果，避免后续误用纯问题缓存。"""
        cases = {x.case_id: x for x in self.lab.examples}
        private, public = cases["q14"], cases["q16"]
        self.assertEqual(private.question, public.question)
        self.assertTrue(private.answerable)
        self.assertFalse(public.answerable)
        self.assertNotEqual(public.scope, private.scope)

    def test_reject_forbidden_reference(self):
        """错误标注也可能泄露文档，在载入教学集时阻止公开组引用私有证据。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ("config", "examples"):
                copytree(ROOT / directory, root / directory)
            path = root / "examples/questions.csv"
            path.write_text(path.read_text(encoding="utf-8").replace("q14,ops,", "q14,public,"),
                            encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "越权"):
                load_lab(root)

    def test_shared_usage_is_not_implicitly_zero(self):
        """无回执和确认零调用分别表示。生成文本和提问不能从默认 repr 泄露。"""
        case = self.lab.examples[0]
        query = Query("trace-1", case.question, case.scope, self.lab.settings.snapshot)
        call = Invocation(trace_id=query.trace_id, invocation_id="ask-1",
                          profile=self.lab.settings.profile, timeout_ms=self.lab.settings.timeout_ms)
        result = Completion(text="敏感响应", model="example", usage=None)
        self.assertNotIn(query.text, repr(query))
        self.assertNotIn(result.text, repr(result))
        self.assertIsNone(result.usage)
        batch = UsageBatch(invocation_id=call.invocation_id, granularity=Granularity.CALL,
                           records=(), expected_count=0)
        batch.validate()
        self.assertEqual(replace(result, usage=batch).usage.expected_count, 0)

    def test_assemble_read_only_pipeline(self):
        """验证应用按配置装配文本模型，启动时不请求生成或检索，也不打开开发会话。"""
        settings = self.lab.settings
        model, retriever, usage, agent_factory = Mock(), Mock(), Mock(), Mock()
        registry = HarnessRegistry(text={settings.profile: lambda: model},
                                   agents={"dev": agent_factory})
        pipeline = build_two_step(settings, harness=registry, retriever=retriever, usage=usage)
        self.assertIs(pipeline.answerer.model, model)
        self.assertIs(pipeline.answerer.usage, usage)
        self.assertIs(pipeline.retriever, retriever)
        self.assertEqual(pipeline.top_k, settings.top_k)
        model.generate.assert_not_called()
        retriever.search.assert_not_called()
        agent_factory.assert_not_called()
