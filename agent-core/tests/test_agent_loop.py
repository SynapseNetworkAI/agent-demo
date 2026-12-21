"""离线回放 models/docs/test-2026-12-20.md 中的两轮响应。"""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openai.types.chat import ChatCompletion

from agent_core.config import ModelConfig
from agent_core.contracts import Answer, Call, Message
from agent_core.engine import run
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
        from agent_core.models.deepseek import DeepSeekModel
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
        self.assertEqual(question, user)
        self.assertEqual(request, self.first.choices[0].message.model_dump(exclude_none=True))
        self.assertEqual(result["role"], "tool")
        self.assertEqual(result["tool_call_id"], request["tool_calls"][0]["id"])
        self.assertEqual(json.loads(result["content"]), {
            "total_gib": 1858.19, "used_gib": 707.08, "free_gib": 1151.11,
        })

    def test_direct_answer_skips_tool(self):
        self.create.side_effect = [self.final]
        self.assertEqual(run(PROMPT, self.model, self.tools, max_steps=1),
                         self.final.choices[0].message.content)
        self.create.assert_called_once()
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

    def test_arguments_and_history(self):
        self.model.decide.side_effect = [self.call, Answer("结果是 5")]
        self.assertEqual(run("计算", self.model, self.tools, max_steps=2), "结果是 5")
        self.tool.assert_called_once_with(a=2, b=3)
        self.model.decide.assert_called_with((
            Message("user", "计算"),
            Message("assistant", self.call.arguments_json, "c1", "add"),
            Message("tool", "5", "c1", "add"),
        ))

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
