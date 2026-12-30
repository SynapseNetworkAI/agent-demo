"""验证同一应用可以按能力选择不同 SDK，错误和计量不会引起重复调用。"""

import logging
import unittest
from unittest.mock import Mock

from agent_harness_sdk.contracts import AgentClient, Invocation, TextModel
from agent_harness_sdk.metering import Granularity, UsageBatch
from agent_harness_sdk.registry import HarnessRegistry, ProfileError
from agent_harness_sdk.telemetry import CallEvent, Phase, log_event, observe_usage


class RoutingTests(unittest.TestCase):
    def test_profile_is_scoped_to_capability(self):
        """RAG 误填开发 Agent 配置时，禁止回退到有工作区写权限的客户端。"""
        model, client = Mock(spec=TextModel), Mock(spec=AgentClient)
        factory = Mock(return_value=client)
        registry = HarnessRegistry(text={"read": lambda: model}, agents={"dev": factory})
        self.assertIs(registry.text("read"), model)
        with self.assertRaises(ProfileError):
            registry.text("dev")
        factory.assert_not_called()
        self.assertIs(registry.agent("dev"), client)
        with self.assertRaises(ProfileError):
            registry.agent("read")

    def test_usage_mismatch_is_logged_without_recording(self):
        """禁止把别的请求计入当前提问。记录错误后保留已得到的业务结果。"""
        sink = Mock()
        batch = UsageBatch(invocation_id="other", expected_count=0, records=(),
                           granularity=Granularity.CALL)
        logger = logging.getLogger("test.usage")
        with self.assertLogs(logger, level="ERROR") as logs:
            observe_usage(sink, "current", lambda: batch, logger=logger)
        sink.record.assert_not_called()
        self.assertIn("current", logs.output[0])

    def test_log_can_join_calls(self):
        """通过 trace 和 invocation 关联一次请求中的不同调用。"""
        logger = logging.getLogger("test.events")
        call = Invocation(trace_id="question-1", invocation_id="gen-2",
                          profile="read", timeout_ms=3000)
        with self.assertLogs(logger, level="INFO") as logs:
            log_event(logger, CallEvent(call, Phase.SUCCEEDED, 45))
        self.assertIn("trace=question-1 invocation=gen-2", logs.output[0])
