"""可直接运行的 SDK 契约测试。业务行为练习单独放在 harness_lab.py。"""

from dataclasses import FrozenInstanceError, fields
from inspect import signature
from unittest.mock import Mock

from agent_harness.config import load_settings
from agent_harness.contracts import Model
from agent_harness.harness import AgentHarness, Harness, HarnessResult
from tests.config_fixture import ConfigTestCase


class HarnessContractTests(ConfigTestCase):
    def test_result_is_an_immutable_conversation_snapshot(self):
        # 调用方只需要会话号、轮次号和回答。候选提交由工作流另行核实。
        result = HarnessResult(session_id="s17", turn_id="t2", answer="检查完毕")
        self.assertEqual({item.name for item in fields(result)}, {"session_id", "turn_id", "answer"})
        with self.assertRaises(FrozenInstanceError):
            result.turn_id = "替换轮次"

    def test_protocol_and_concrete_entry_accept_the_same_calls(self):
        # 只绑定参数，不执行尚待手写的 run。session_id 必填，避免误把工作区当成会话号。
        for entry in (Harness.run, AgentHarness.run):
            with self.subTest(entry=entry):
                params = signature(entry)
                params.bind(None, "问题", session_id="s17")
                params.bind(None, "问题", session_id="s17", workspace=self.root)
                with self.assertRaises(TypeError):
                    params.bind(None, "问题")
                with self.assertRaises(TypeError):
                    params.bind(None, "问题", "s17")
                self.assertIs(params.return_annotation, HarnessResult)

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
