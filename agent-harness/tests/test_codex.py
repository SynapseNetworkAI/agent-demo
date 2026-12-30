"""使用官方 SDK 的签名约束替身，不联网、不读取本机登录态或项目文件。"""

import os
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import uuid4

from agent_harness_sdk.contracts import Invocation, SessionScope
from agent_harness_sdk.errors import CallError, SessionError


@unittest.skipUnless(find_spec("openai_codex"), "需要 codex 可选依赖")
class CodexTests(unittest.TestCase):
    def setUp(self):
        from openai_codex import AsyncThread
        from agent_harness_sdk.providers.codex import CodexAgentClient

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = CodexAgentClient(profile="code", model="demo", home_root=root / "home",
                                       workspace_root=root / "work", request_timeout_seconds=5)
        self.scope = SessionScope(str(uuid4()), root)
        self.call = Invocation(trace_id="trace", invocation_id="attempt", profile="code", timeout_ms=5000)
        self.factory = self.enterContext(patch("agent_harness_sdk.providers.codex.AsyncCodex", autospec=True))
        self.sdk = self.factory.return_value
        self.thread = create_autospec(AsyncThread, instance=True)
        self.thread.id = "thread-1"
        self.sdk.thread_start.return_value = self.thread
        self.sdk.thread_resume.return_value = self.thread
        self.thread.run.return_value = SimpleNamespace(
            status=SimpleNamespace(value="completed"), id="turn-1", final_response="完成",
            duration_ms=42, usage=SimpleNamespace(total=SimpleNamespace(
                input_tokens=12, cached_input_tokens=5, cache_write_input_tokens=0,
                output_tokens=4, total_tokens=16)),
        )

    def test_fresh_thread_is_read_only_and_produces_receipt(self):
        """普通输入只能获得配置中的权限，首轮可使用新线程的累计用量。"""
        from openai_codex import ApprovalMode, Sandbox

        with self.client.open(scope=self.scope, external_session_id=None) as session:
            self.thread.run.assert_not_awaited()
            result = session.run(self.call, prompt="读代码")
        self.assertEqual(result.external_turn_id, "turn-1")
        self.assertEqual(result.usage.records[0].input_tokens, 7)
        self.assertEqual(result.usage.records[0].total_tokens, 16)
        self.assertIs(self.sdk.thread_start.call_args.kwargs["sandbox"], Sandbox.read_only)
        self.assertIs(self.thread.run.call_args.kwargs["approval_mode"], ApprovalMode.deny_all)
        self.sdk.close.assert_awaited_once()

    def test_resume_does_not_reprice_thread_total(self):
        """恢复后不能再次对历史线程总量收费。"""
        with self.client.open(scope=self.scope, external_session_id="thread-1") as session:
            result = session.run(self.call, prompt="继续")
        self.sdk.thread_start.assert_not_awaited()
        self.assertIsNone(result.usage)

    def test_wrong_thread_fails_before_input(self):
        """恢复错会话时既不发送，也不自动开新会话。"""
        with self.assertRaises(SessionError):
            with self.client.open(scope=self.scope, external_session_id="other"):
                self.fail("会话不应打开")
        self.thread.run.assert_not_awaited()
        self.sdk.thread_start.assert_not_awaited()
        self.sdk.close.assert_awaited_once()

    def test_timeout_closes_runtime(self):
        """已发送后超时，结果未知，保留异常链并清理进程。"""
        self.thread.run.side_effect = TimeoutError("secret")
        with self.assertRaises(CallError) as raised:
            with self.client.open(scope=self.scope, external_session_id=None) as session:
                session.run(self.call, prompt="执行")
        self.assertNotIn("secret", str(raised.exception))
        self.assertIsInstance(raised.exception.__cause__, TimeoutError)
        self.thread.run.assert_awaited_once()
        self.sdk.close.assert_awaited_once()

    def test_close_error_cannot_replace_original_error(self):
        """宿主失去租约后关闭异常也不能改变原异常类型，更不能将任务判为可重发。"""
        self.sdk.close.side_effect = OSError("internal-key")
        with self.assertLogs("agent_harness_sdk.providers.codex", level="ERROR") as logs:
            with self.assertRaisesRegex(RuntimeError, "租约失效"):
                with self.client.open(scope=self.scope, external_session_id=None):
                    raise RuntimeError("租约失效")
        self.assertNotIn("internal-key", str(logs.output))
        self.thread.run.assert_not_awaited()

    def test_child_does_not_receive_unrelated_credentials(self):
        """SDK 默认合并环境，必须显式清空宿主已有凭据且不能修改主进程环境。"""
        with patch.dict(os.environ, {"GH_TOKEN": "secret", "APP_PRIVATE_TOKEN": "secret"}):
            with self.client.open(scope=self.scope, external_session_id=None):
                env = self.factory.call_args.args[0].env
                self.assertEqual(env["CODEX_HOME"], str(self.client.home_root))
                self.assertEqual(env["APP_PRIVATE_TOKEN"], "")
                self.assertEqual(env["GH_TOKEN"], "")
                self.assertEqual(os.environ["GH_TOKEN"], "secret")

    def test_read_only_replay_validates_real_sdk_items_and_workspace(self):
        """按真实 SDK 的联合类型解析一轮消息。错工作区必须拒绝，严禁通过 resume 读取历史。"""
        from openai_codex.generated.v2_all import AbsolutePathBuf, ThreadItem, TurnStatus
        from agent_harness_sdk.providers.codex import codex_messages

        self.client.initialize()
        cwd = self.client.workspace_root
        turn = SimpleNamespace(id="turn-1", status=TurnStatus("completed"), items=[
            ThreadItem.model_validate({"type": "userMessage", "id": "q", "content": [
                {"type": "text", "text": "问题", "text_elements": []}]}),
            ThreadItem.model_validate({"type": "agentMessage", "id": "a", "text": "回答"}),
        ])
        self.thread.read.return_value = SimpleNamespace(
            thread=SimpleNamespace(id="thread-1", cwd=AbsolutePathBuf(str(cwd)), turns=[turn]))
        with patch("agent_harness_sdk.providers.codex.AsyncThread", return_value=self.thread):
            args = dict(home=self.client.home_root, session_id="thread-1", turn_id="turn-1")
            items = codex_messages(**args, authorize=lambda path: path == cwd)
            self.assertEqual([(item.role, item.content) for item in items],
                             [("user", "问题"), ("assistant", "回答")])
            with self.assertRaises(ValueError):
                codex_messages(**args, authorize=lambda path: False)
        self.sdk.thread_resume.assert_not_awaited()
        self.thread.run.assert_not_awaited()
