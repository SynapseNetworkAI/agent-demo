"""直接从 SDK 公共工厂创建会话，不借用 Workflow、任务库或真实模型服务。"""

import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from agent_harness_sdk.contracts import Invocation, PermissionMode, SessionScope
from agent_harness_sdk.errors import CallError, FailureKind, SessionError
from agent_harness_sdk.factory import deepseek_client, local_client


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scope = SessionScope(namespace=str(uuid4()), workspace=self.root)
        self.call = Invocation(trace_id="q", invocation_id="a", profile="dev", timeout_ms=5000)

    @unittest.skipUnless(find_spec("deepseek_harness"), "需要 deepseek 可选依赖")
    def test_deepseek_resume_refuses_a_different_session(self):
        """恢复返回了其他会话时必须在发送前退出，不能新建会话再试。"""
        with patch("agent_harness_sdk.providers.deepseek.DeepSeekHarness", autospec=True) as factory:
            client = deepseek_client(profile="dev", model="demo", home_root=self.root / "home",
                                     workspace_root=self.root / "work", request_timeout_seconds=5,
                                     permission_mode=PermissionMode.READ_ONLY)
            runtime = factory.return_value.__enter__.return_value
            runtime.resume_session.return_value.id = "unexpected"
            with self.assertRaises(SessionError):
                with client.open(scope=self.scope, external_session_id="bound"):
                    self.fail("错误会话不可用")
            runtime.resume_session.assert_called_once_with("bound", {"permission_mode": "read-only"})
            runtime.resume_session.return_value.run.assert_not_called()
            runtime.start_session.assert_not_called()
            factory.return_value.__exit__.assert_called_once()

    @unittest.skipUnless(find_spec("agent_harness"), "需要 local 可选依赖")
    def test_local_result_is_a_single_turn_receipt(self):
        """一次本地运行可能产生多条消息，公共层只把本轮统计关联到一个调用号。"""
        from agent_harness import FinishReason

        with patch("agent_harness.AgentHarness", autospec=True) as factory:
            engine = factory.return_value
            engine.settings = SimpleNamespace(agent=SimpleNamespace(timeout=5),
                                              model=SimpleNamespace(provider="local", model="demo"))
            handle = engine.start_session.return_value
            handle.id = "issued"
            handle.run.return_value = SimpleNamespace(
                session_id=handle.id, turn_id="t1", finish_reason=FinishReason.COMPLETED,
                final_response="完成", duration_ms=4,
                usage=SimpleNamespace(input_tokens=10, output_tokens=2, total_tokens=12))
            client = local_client(profile="dev", now_ms=lambda: 1700000000000)
            with client.open(scope=self.scope, external_session_id=None) as session:
                handle.run.assert_not_called()
                result = session.run(self.call, prompt="提问")
            handle.run.assert_called_once_with("提问")
            self.assertEqual((result.external_session_id, result.external_turn_id), ("issued", "t1"))
            self.assertEqual(result.usage.invocation_id, "a")
            record, = result.usage.records
            self.assertEqual((record.source_call_id, record.total_tokens), ("@turn", 12))

    @unittest.skipUnless(find_spec("deepseek_harness"), "需要 deepseek 可选依赖")
    def test_deepseek_timeout_is_not_a_rejection(self):
        """网络超时不证明输入被拒绝。保留未知采集范围，禁止 SDK 自动重发任务。"""
        with patch("agent_harness_sdk.providers.deepseek.DeepSeekHarness", autospec=True) as factory:
            client = deepseek_client(profile="dev", model="demo", home_root=self.root / "home",
                                     workspace_root=self.root / "work", request_timeout_seconds=5,
                                     permission_mode=PermissionMode.READ_ONLY)
            handle = factory.return_value.__enter__.return_value.start_session.return_value
            handle.id = "issued"
            handle.run.side_effect = TimeoutError("sensitive")
            with client.open(scope=self.scope, external_session_id=None) as session:
                with self.assertRaises(CallError) as caught:
                    session.run(self.call, prompt="提问")
            handle.run.assert_called_once()
            self.assertIs(caught.exception.failure.kind, FailureKind.TIMEOUT)
            self.assertIsNone(caught.exception.usage.expected_count)
            self.assertNotIn("sensitive", str(caught.exception))
