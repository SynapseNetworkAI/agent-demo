"""可直接运行的 SDK 契约测试。业务行为练习单独放在 harness_lab.py。"""

from dataclasses import FrozenInstanceError, fields
from inspect import signature
from unittest.mock import Mock

from agent_harness.config import load_settings
from agent_harness.contracts import Message, Model
from agent_harness import AgentHarness, FinishReason, Harness, RunResult
from agent_harness.session.sqllite import SQLiteSessionStore
from tests.config_fixture import ConfigTestCase
from tests.sqlite_fixture import prepare_database


class HarnessContractTests(ConfigTestCase):
    def test_read_turn_keeps_positions_and_only_loads_tool_text_on_request(self):
        prepare_database(self.db)
        with SQLiteSessionStore(self.db) as store:
            store.save_turn("a", "first", (Message("user", "问题", turn_id="first"),
                                           Message("assistant", "回答", turn_id="first")))
            store.save_turn("a", "second", (
                Message("user", "查磁盘", turn_id="second"),
                Message("assistant", "参数", "c", "disk", raw_message="协议原文", turn_id="second"),
                Message("tool", "详细结果", "c", "disk", turn_id="second"),
                Message("assistant", "完成", turn_id="second"),
            ))
        sdk = AgentHarness(settings=load_settings(self.path))
        self.assertEqual(sdk.read_turn("b", "second"), ())
        lines = sdk.read_turn("a", "second")
        self.assertEqual([p for p, _ in lines], [2, 3, 4, 5])
        self.assertEqual([m.text for _, m in lines], ["查磁盘", "", "", "完成"])
        self.assertTrue(all(m.raw_message is None for _, m in lines))
        full = sdk.read_turn("a", "second", include_tool_text=True)
        self.assertEqual([p for p, _ in full], [2, 3, 4, 5])
        self.assertEqual([m.text for _, m in full], ["查磁盘", "参数", "详细结果", "完成"])
        self.assertTrue(all(m.raw_message is None for _, m in full))
        self.assertEqual(sdk.read_turn("b", "second", include_tool_text=True), ())
        self.sdk.assert_not_called()

    def test_result_is_an_immutable_conversation_snapshot(self):
        result = RunResult(session_id="s17", turn_id="t2", final_response="检查完毕",
                           finish_reason=FinishReason.COMPLETED)
        self.assertTrue({"session_id", "turn_id", "final_response", "finish_reason",
                         "model_calls", "tool_calls", "usage", "duration_ms"} <= {f.name for f in fields(result)})
        with self.assertRaises(FrozenInstanceError):
            result.turn_id = "替换轮次"

    def test_protocol_and_concrete_entry_accept_the_same_calls(self):
        # 首次调用不能注入 Workflow 编号。恢复必须提供 SDK 生成的编号。
        for entry in (Harness, AgentHarness):
            start = signature(entry.start_session)
            resume = signature(entry.resume_session)
            start.bind(None, workspace=self.root)
            resume.bind(None, "existing", workspace=self.root)
            with self.assertRaises(TypeError):
                start.bind(None, session_id="workflow")
            with self.assertRaises(TypeError):
                resume.bind(None)

    def test_constructor_does_not_start_a_turn_or_open_the_database(self):
        # ConfigTestCase.sdk 是被替换的供应商客户端。构造自研 SDK 时不应创建供应商客户端。
        model = Mock(spec=Model)
        harness = AgentHarness(settings=load_settings(self.path), registry=self.registry, model=model)
        self.assertIs(harness.model, model)
        self.assertIs(harness.registry, self.registry)
        self.assertFalse(self.db.exists())
        self.sdk.assert_not_called()
        model.decide.assert_not_called()

    def test_instances_do_not_share_a_mutable_registry(self):
        # 调用方为一个实例注册的工具不能自动授权给另一个实例。
        settings = load_settings(self.path)
        first = AgentHarness(settings=settings)
        second = AgentHarness(settings=settings)
        first.registry.register("private_tool", Mock(), description="仅供本实例", parameters={"type": "object"})
        self.assertIn("private_tool", first.registry.tools())
        self.assertNotIn("private_tool", second.registry.tools())
        self.assertIn("get_disk_space", second.registry.tools())
        self.sdk.assert_not_called()
