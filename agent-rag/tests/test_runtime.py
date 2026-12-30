"""离线串联 RAG 配置、公共文本客户端与计量，确保测试不使用付费密钥。"""

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

from agent_harness_sdk.errors import CallError
from agent_harness_sdk.metering import UsageConflict
from agent_harness_sdk.registry import ProfileError
from agent_rag.__main__ import main
from agent_rag.runtime import build_runtime

ROOT = Path(__file__).resolve().parents[1]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(ROOT / "config", self.root / "config")
        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-key"}))
        self.body = {"id": "m1", "created": 1798274599, "model": "deepseek-flash",
                     "choices": [{"finish_reason": "stop", "message": {"content": "私有回答"}}],
                     "usage": {"prompt_tokens": 10, "prompt_cache_hit_tokens": 2,
                               "prompt_cache_miss_tokens": 8, "completion_tokens": 2, "total_tokens": 12}}
        self.requests = []

        def handler(request):
            self.requests.append(request)
            return httpx.Response(200, json=self.body)

        self.runtime = build_runtime(self.root, trace_id="question-1", transport=httpx.MockTransport(handler))

    def test_agentic_shares_config_and_keeps_planner_receipt(self):
        """规划和最终生成有两个独立调用号，同属一个问题，调用前不读取测试集。"""
        retriever, planner = Mock(), Mock()
        loop = self.runtime.agentic(retriever, planner, clock_ms=lambda: 42)
        self.assertIs(loop.planner, planner)
        self.assertIs(loop.retriever, retriever)
        self.assertEqual((loop.max_searches, loop.top_k, loop.clock_ms()), (2, 3, 42))
        first = loop.new_call("question-1", 2000)
        second = loop.new_call("question-1", 1500)
        self.runtime.generate_for(first, instruction="规划", content="输入")
        loop.answerer.generate(second, instruction="回答", content="证据")
        files = list((self.root / "data/usage").glob("*.json"))
        self.assertEqual({f.stem for f in files}, {first.invocation_id, second.invocation_id})
        self.assertEqual({json.loads(f.read_text())["trace_id"] for f in files}, {"question-1"})
        self.assertEqual(len(self.requests), 2)

    def test_cli_probe_never_generates_or_loads_corpus(self):
        """只配置模型就能探活。没有语料文件也不会读取答案或提交生成请求。"""
        response = httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        with patch("agent_harness_sdk.health.httpx.get", return_value=response) as get, \
                patch("agent_rag.runtime.RagRuntime.generate") as generate, patch("sys.stdout", io.StringIO()):
            main(["check-model", "--root", str(self.root)])
        get.assert_called_once()
        generate.assert_not_called()
        self.assertFalse((self.root / "data").exists())

    def test_cli_generation_is_explicit(self):
        """只有明确指定 generate 和输入才会调用一次模型，通过同一出口记录费用。"""
        with patch("agent_rag.runtime.build_runtime", return_value=self.runtime), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            main(["generate", "--root", str(self.root), "--prompt", "测试问题"])
        self.assertIn("私有回答", out.getvalue())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(list((self.root / "data/usage").glob("*.json"))), 1)

    def test_generation_records_once_and_keeps_text_out_of_usage(self):
        """相同回执重放不能重复计费，RAG 本地实验记录不得保存原文、提示词和密钥。"""
        result = self.runtime.generate(instruction="回答", content="私有问题")
        self.assertEqual(result.text, "私有回答")
        self.assertEqual(self.runtime.usage.record(result.usage), 0)
        path, = (self.root / "data" / "usage").glob("*.json")
        raw = path.read_text()
        row = json.loads(raw)
        self.assertEqual(row["trace_id"], "question-1")
        self.assertEqual(row["records"][0]["total_tokens"], 12)
        self.assertGreater(row["records"][0]["charge"]["money"]["cost_amount"], 0)
        for forbidden in ("私有问题", "私有回答", "offline-key"):
            self.assertNotIn(forbidden, raw)
        self.assertEqual(len(self.requests), 1)
        path.write_text("{}", encoding="utf-8")
        with self.assertRaises(UsageConflict):
            self.runtime.usage.record(result.usage)
        self.assertEqual(path.read_text(), "{}")

    def test_failed_completion_retains_usage(self):
        """模型输出被截断时，计量仍发生一次，生成失败照常向上抛。"""
        self.body["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(CallError):
            self.runtime.generate(instruction="回答", content="问题")
        self.assertEqual(len(list((self.root / "data/usage").glob("*.json"))), 1)
        self.assertEqual(len(self.requests), 1)

    def test_runtime_only_exposes_text_and_binds_pipeline(self):
        """读配置、创建问答对象都不会启动开发 Agent 或访问模型。"""
        with self.assertRaises(ProfileError):
            self.runtime.registry.agent(self.runtime.settings.profile)
        pipeline = self.runtime.two_step(Mock())
        self.assertIs(pipeline.answerer.usage, self.runtime.usage)
        self.assertFalse(self.requests)
        self.assertFalse((self.root / "data").exists())
        first = self.runtime.new_call("question-1", 1000)
        second = self.runtime.new_call("question-1", 800)
        self.assertNotEqual(first.invocation_id, second.invocation_id)
        self.assertEqual(second.timeout_ms, 800)
        with self.assertRaises(ValueError):
            self.runtime.new_call("other", 700)
        with self.assertRaises(TimeoutError):
            self.runtime.new_call("question-1", 0)
