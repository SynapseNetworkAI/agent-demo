"""用本地 HTTP 回放验证真实文本适配器，禁止测试连到付费服务。"""

import json
import os
import unittest
from unittest.mock import patch

import httpx

from agent_harness_sdk.contracts import Invocation
from agent_harness_sdk.errors import CallError, FailureKind, SetupError
from agent_harness_sdk.providers.text import ChatModel, ChatSettings


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"TEST_MODEL_KEY": "private-for-test"}))
        self.config = ChatSettings(profile="qa", provider="deepseek-official",
                                   base_url="https://test.invalid/v1", model="demo",
                                   api_key_env="TEST_MODEL_KEY", max_tokens=400)
        self.call = Invocation(profile="qa", trace_id="query", invocation_id="gen", timeout_ms=2200)
        self.body = {
            "id": "r-1", "model": "demo", "created": 1700000000,
            "choices": [{"finish_reason": "stop", "message": {"content": "回答"}}],
            "usage": {"prompt_tokens": 10, "prompt_cache_hit_tokens": 3,
                      "prompt_cache_miss_tokens": 7, "completion_tokens": 2, "total_tokens": 12},
        }
        self.requests = []

    def generate(self, status=200):
        def reply(request):
            self.requests.append(request)
            return httpx.Response(status, json=self.body)

        model = ChatModel(self.config, transport=httpx.MockTransport(reply))
        return model.generate(self.call, instruction="仅依据证据", content="问题与原文")

    def test_read_only_call(self):
        """问答与指令分离，禁止发送工具；缓存命中从输入中扣除，避免双计。"""
        result = self.generate()
        request, = self.requests
        payload = json.loads(request.content)
        self.assertEqual(str(request.url), "https://test.invalid/v1/chat/completions")
        self.assertEqual([row["role"] for row in payload["messages"]], ["system", "user"])
        self.assertNotIn("tools", payload)
        self.assertEqual(request.extensions["timeout"]["read"], 2.2)
        self.assertEqual(result.text, "回答")
        self.assertEqual(result.usage.invocation_id, "gen")
        item, = result.usage.records
        self.assertEqual((item.input_tokens, item.cache_read_tokens, item.total_tokens), (7, 3, 12))

    def test_incomplete_reply_keeps_cost(self):
        """截断的回复不能当作完整答案，已有用量随异常返回给应用。"""
        self.body["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(CallError) as raised:
            self.generate()
        self.assertEqual(raised.exception.usage.records[0].total_tokens, 12)
        self.assertEqual(len(self.requests), 1)

    def test_http_failure_does_not_retry_or_expose_body(self):
        """HTTP 错误只保留脱敏分类，避免重发和泄漏。"""
        self.body = {"error": "private-for-test"}
        with self.assertRaises(CallError) as raised:
            self.generate(401)
        self.assertEqual(raised.exception.failure.kind, FailureKind.REJECTED)
        self.assertNotIn("private-for-test", str(raised.exception))
        self.assertEqual(len(self.requests), 1)

    def test_missing_credential_never_sends(self):
        """缺失密钥是配置错误，发送前中止，不能改用其他供应商。"""
        with patch.dict(os.environ, {"TEST_MODEL_KEY": ""}), self.assertRaises(SetupError):
            self.generate()
        self.assertEqual(self.requests, [])

    def test_stop_cannot_hide_a_server_tool(self):
        """服务端工具可能伴随 stop 返回。只读文本契约拒绝这种结果，仍保留已知用量。"""
        self.body["choices"][0]["message"]["server_tool_calls"] = [{"type": "search"}]
        with self.assertRaises(CallError) as raised:
            self.generate()
        self.assertEqual(raised.exception.usage.records[0].total_tokens, 12)
        self.assertEqual(len(self.requests), 1)

    def test_bad_usage_does_not_repeat_generation(self):
        """用量算术不一致时只记录诊断，不能破坏已有回答或再次计费。"""
        self.body["usage"]["prompt_cache_hit_tokens"] = 5
        with self.assertLogs("agent_harness_sdk.telemetry", level="ERROR") as logs:
            answer = self.generate()
        self.assertEqual(answer.text, "回答")
        self.assertIsNone(answer.usage)
        self.assertNotIn("问题与原文", str(logs.output))
        self.assertEqual(len(self.requests), 1)

    def test_no_usage_is_not_zero(self):
        """供应商未返回用量时仍可读到答案，不能当作免费。"""
        del self.body["usage"]
        self.assertIsNone(self.generate().usage)
