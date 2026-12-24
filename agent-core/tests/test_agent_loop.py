"""离线回放 models/docs/test-2026-12-20.md 中的两轮响应。"""

import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from openai import omit
from openai.types.chat import ChatCompletion

from agent_core.config import DEFAULT_CONFIG, AgentConfig, ModelConfig, SessionConfig, Settings
from agent_core.context import ContextManager
from agent_core.context.token_meter import create_token_meter
from agent_core.contracts import Answer, Call, Message
from agent_core.engine import run
from agent_core.models.deepseek import DeepSeekModel
from agent_core.session.in_memory import InMemorySession
from agent_core.tools.bootstrap import create_default_registry



FIXTURE = Path(__file__).parent / "fixtures" / "deepseek_disk.json"
PROMPT = "磁盘还剩多少"


class DeepSeekLoopTests(unittest.TestCase):
    def setUp(self):
        # 保留 SDK 响应结构，用占位文本验证扩展字段是否原样回传。
        first, final = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.first = ChatCompletion.model_validate(first)
        self.final = ChatCompletion.model_validate(final)
        self.enterContext(patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test"}))
        sdk = self.enterContext(patch("agent_core.models.deepseek.OpenAI"))
        self.create = sdk.return_value.chat.completions.create
        self.create.side_effect = [self.first, self.final]
        self.enterContext(patch("builtins.print"))
        registry = create_default_registry()
        # 固定回放配置，开发者切换 application.toml 的供应商不影响测试。
        config = ModelConfig(provider="deepseek", model="deepseek-flash",
                             base_url="https://test.invalid", api_key_env="DEEPSEEK_API_KEY",
                             timeout=10, max_retries=0, max_tokens=1024, temperature=0,
                             thinking=True, web_search=True)
        self.model = DeepSeekModel(config, registry)
        self.tools = registry.tools()

        # 只替换系统查询，仍然执行项目中的 get_disk_space 和单位换算。
        gib = 1024**3
        self.disk = self.enterContext(patch("agent_core.tools.system.system_info.shutil.disk_usage"))
        self.disk.return_value = tuple(round(n * gib) for n in (1858.19, 707.08, 1151.11))

    def test_disk_round_trip(self):
        answer = run(PROMPT, self.model, self.tools, max_steps=2)
        self.assertEqual(answer, self.final.choices[0].message.content)
        self.assertIn("1151.11 GiB", answer)
        self.disk.assert_called_once_with("/")
        self.assertEqual(self.create.call_count, 2)

        first, second = self.create.call_args_list
        user = {"role": "user", "content": PROMPT}
        self.assertEqual(first.kwargs["messages"], [user])
        schemas = first.kwargs["extra_body"]["tools"]
        names = [s["function"]["name"] for s in schemas if s["type"] == "function"]
        self.assertIn("get_disk_space", names)

        # 第二轮必须发送完整调用请求，并用同一个 ID 关联工具结果。
        question, request, result = second.kwargs["messages"]
        # turn_id 仅用于本地分组，模型接口只接收供应商约定的消息字段。
        for item in (question, request, result):
            self.assertNotIn("turn_id", item)
        self.assertEqual(question, user)
        self.assertEqual(request, self.first.choices[0].message.model_dump(exclude_none=True))
        self.assertEqual(result["role"], "tool")
        self.assertEqual(result["tool_call_id"], request["tool_calls"][0]["id"])
        self.assertEqual(json.loads(result["content"]), {
            "total_gib": 1858.19, "used_gib": 707.08, "free_gib": 1151.11,
        })

    @patch("agent_core.models.deepseek.create_token_meter", wraps=create_token_meter)
    def test_meter_reuses_the_two_requests(self, select_meter):
        # 两轮请求共用一个计量器，消息和工具都应与实际发送给 SDK 的一致。
        config = replace(self.model.config,
                         tokenizer_path=DEFAULT_CONFIG.parent / "tokenizers/deepseek/tokenizer.json")
        model = DeepSeekModel(config, self.model.registry)
        session = InMemorySession()
        meter = model.meter
        assert meter is not None
        settings = Settings(AgentConfig(2, 10, 1), config, SessionConfig("memory", Path("unused"), False))
        with patch.object(meter, "count_payload", wraps=meter.count_payload) as measure, \
             ContextManager.open(model, settings) as manager:
            run(PROMPT, model, self.tools, max_steps=2, session=session, context_manager=manager)
        select_meter.assert_called_once_with(config)
        measured = [call.args[0] for call in measure.call_args_list]
        # 两次请求的工具定义相同，初始化时只计量一次。消息随工具结果变化。
        tools = measured[0]
        self.assertEqual(measured.count(tools), 1)
        for request in self.create.call_args_list:
            self.assertIn(request.kwargs["messages"], measured)
            self.assertEqual(tools, request.kwargs["extra_body"]["tools"])

        # 最后一条是最终回答。去掉它就能恢复第二次请求前的会话快照。
        second = self.create.call_args_list[1].kwargs["messages"]
        self.assertEqual(meter.count(session.snapshot()[:-1]), meter.count_payload(second))

    def test_direct_answer_skips_tool(self):
        self.create.side_effect = [self.final]
        self.assertEqual(run(PROMPT, self.model, self.tools, max_steps=1),
                         self.final.choices[0].message.content)
        self.create.assert_called_once()
        self.disk.assert_not_called()

    def test_text_generation_keeps_tools_out_of_summary_only(self):
        # 同一个实例先生成摘要，再做普通决策。两次请求使用各自的工具和输出配置。
        self.create.side_effect = [self.final, self.first]
        messages = (Message("user", "资料"),)
        text = self.model.generate_text(messages, max_tokens=150)
        self.assertEqual(text, self.final.choices[0].message.content.strip())
        self.assertIsInstance(self.model.decide(messages), Call)
        summary, chat = (call.kwargs for call in self.create.call_args_list)
        self.assertEqual(summary["model"], chat["model"])
        self.assertEqual(summary["max_tokens"], 150)
        self.assertNotIn("tools", summary)
        self.assertIs(summary["tool_choice"], omit)
        self.assertEqual(summary["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertEqual(chat["max_tokens"], self.model.config.max_tokens)
        self.assertEqual(chat["extra_body"]["tools"][0]["type"], "deepseek_web_search")
        self.assertEqual(chat["extra_body"]["thinking"]["type"], "enabled")
        self.disk.assert_not_called()

    def test_text_generation_rejects_unusable_responses(self):
        for reason, content, tools in (("length", "半条摘要", None), ("stop", " ", None),
                                       ("tool_calls", "", self.first.choices[0].message.tool_calls),
                                       ("stop", "意外工具", self.first.choices[0].message.tool_calls)):
            with self.subTest(reason=reason, content=content):
                response = self.final.model_copy(deep=True)
                choice = response.choices[0]
                choice.finish_reason = reason
                choice.message.content = content
                choice.message.tool_calls = tools
                self.create.side_effect = [response]
                with self.assertRaises(ValueError):
                    self.model.generate_text((Message("user", "资料"),), max_tokens=80)
        self.final.choices = []
        self.create.side_effect = [self.final]
        with self.assertRaisesRegex(RuntimeError, "候选"):
            self.model.generate_text((Message("user", "资料"),), max_tokens=80)
        self.disk.assert_not_called()

    def test_last_step_does_not_execute_tool(self):
        with self.assertRaisesRegex(RuntimeError, "最大模型决策次数"):
            run(PROMPT, self.model, self.tools, max_steps=1)
        self.disk.assert_not_called()

    def test_truncated_call_is_not_executed(self):
        self.first.choices[0].finish_reason = "length"
        with self.assertRaisesRegex(RuntimeError, "length"):
            run(PROMPT, self.model, self.tools)
        self.disk.assert_not_called()


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.tool = Mock(return_value="5")
        self.tools = {"add": self.tool}
        self.call = Call("c1", "add", '{"a":2,"b":3}')
        self.enterContext(patch("builtins.print"))

    @patch("agent_core.engine.uuid4", return_value="turn-1")
    def test_arguments_and_history(self, new_id):
        self.model.decide.side_effect = [self.call, Answer("结果是 5")]
        self.assertEqual(run("计算", self.model, self.tools, max_steps=2), "结果是 5")
        # 模型决策两次，只在进入本轮时生成一次 ID。
        new_id.assert_called_once_with()
        self.tool.assert_called_once_with(a=2, b=3)
        self.model.decide.assert_called_with((
            Message("user", "计算", turn_id="turn-1"),
            Message("assistant", self.call.arguments_json, "c1", "add", turn_id="turn-1"),
            Message("tool", "5", "c1", "add", turn_id="turn-1"),
        ))

    def test_repeated_prompt_starts_a_new_turn_in_the_same_session(self):
        session = InMemorySession("study")
        system = Message("system", "使用中文回答")
        session.append(system)
        self.model.decide.return_value = Answer("你好！")
        run("你好", self.model, {}, session=session)
        before = session.snapshot()
        run("你好", self.model, {}, session=session)

        # 同一个会话对象连续提问，问题和答案即使相同也要分成两轮。
        messages = session.snapshot()
        self.assertEqual(messages[:3], before)
        self.assertIsNone(messages[0].turn_id)
        first, second = messages[1].turn_id, messages[3].turn_id
        assert first and second, "两次提问都需要非空的 turn_id"
        self.assertNotEqual(first, second)
        self.assertEqual([m.turn_id for m in messages], [None, first, first, second, second])
        self.assertEqual(session.turn_messages(first), messages[1:3])
        self.assertEqual(session.turn_messages(second), messages[3:])
        self.assertEqual(session.turn_messages("missing"), ())

    def test_invalid_calls_never_run(self):
        for name, args in [("unknown", "{}"), ("add", "{"), ("add", "[]")]:
            with self.subTest(name=name, args=args):
                self.model.decide.return_value = Call("c1", name, args)
                with self.assertRaises(ValueError):
                    run("计算", self.model, self.tools)
        self.tool.assert_not_called()

    def test_duplicate_id_executes_only_once(self):
        self.model.decide.side_effect = [self.call, self.call]
        with self.assertRaisesRegex(RuntimeError, "重复"):
            run("计算", self.model, self.tools)
        self.tool.assert_called_once_with(a=2, b=3)
