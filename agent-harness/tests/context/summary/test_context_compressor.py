"""只模拟 Model，验证统一摘要器的输入、预算边界和输出。"""

import json
import unittest
from unittest.mock import Mock

from agent_harness.context.summary import ContextCompressor
from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import Message, Model


class ContextCompressorTests(unittest.TestCase):
    def setUp(self):
        self.model = Mock(spec=Model)
        self.model.meter = Mock(spec=TokenMeter)
        self.model.meter.count.return_value = 200
        self.model.generate_text.return_value = "  t2 查询时剩余 10 GB。\n"
        self.compressor = ContextCompressor(self.model, input_budget=200)
        self.turn = (
            Message("user", "查询磁盘", turn_id="t2"),
            Message("assistant", "{}", "c1", "disk", raw_message='{"id":"不应回放"}', turn_id="t2"),
            Message("tool", "10 GB", "c1", "disk", turn_id="t2"),
            Message("assistant", "还剩 10 GB。", turn_id="t2"),
        )

    def test_incremental_input_and_exact_budget(self):
        # 旧摘要只出现一次，新增的工具请求和结果以数据形式保留。
        material = (Message("user", "旧摘要 S1"),) + self.turn
        result = self.compressor.summarize(material, max_tokens=80)
        self.assertEqual(result, Message("user", "t2 查询时剩余 10 GB。"))
        self.model.generate_text.assert_called_once()
        messages = self.model.generate_text.call_args.args[0]
        self.model.meter.count.assert_called_once_with(messages)
        self.assertEqual(self.model.generate_text.call_args.kwargs, {"max_tokens": 80})
        self.assertEqual([m.role for m in messages], ["system", "user"])
        records = json.loads(messages[1].text)
        self.assertEqual([record["text"] for record in records], [m.text for m in material])
        self.assertEqual(records[2]["call_id"], records[3]["call_id"])
        self.assertEqual(records[3]["tool"], "disk")
        self.assertEqual(records[3]["turn"], "t2")
        self.assertNotIn("raw_message", messages[1].text)
        self.assertNotIn("不应回放", messages[1].text)
        self.model.decide.assert_not_called()

    def test_initial_summary_contains_only_supplied_turn(self):
        self.compressor.summarize(self.turn, max_tokens=80)
        messages = self.model.generate_text.call_args.args[0]
        records = json.loads(messages[1].text)
        self.assertEqual([r["role"] for r in records], ["user", "assistant", "tool", "assistant"])

    def test_over_budget_does_not_truncate_or_send(self):
        self.model.meter.count.return_value = 201
        with self.assertRaisesRegex(ValueError, "201.*200"):
            self.compressor.summarize(self.turn, max_tokens=80)
        self.model.generate_text.assert_not_called()

    def test_summary_cap_is_default_and_cannot_be_exceeded(self):
        compressor = ContextCompressor(self.model, input_budget=200, summary_cap=80)
        compressor.summarize(self.turn)
        self.assertEqual(self.model.generate_text.call_args.kwargs["max_tokens"], 80)
        compressor.summarize(self.turn, max_tokens=40)
        self.assertEqual(self.model.generate_text.call_args.kwargs["max_tokens"], 40)
        with self.assertRaisesRegex(ValueError, "summary_cap"):
            compressor.summarize(self.turn, max_tokens=81)
        self.assertEqual(self.model.generate_text.call_count, 2)

    def test_invalid_inputs_fail_before_generation(self):
        with self.assertRaisesRegex(ValueError, "材料"):
            self.compressor.summarize((), max_tokens=80)
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "input_budget"):
                    ContextCompressor(self.model, input_budget=value)
                with self.assertRaisesRegex(ValueError, "max_tokens"):
                    self.compressor.summarize(self.turn, max_tokens=value)
        self.model.meter.count.assert_not_called()
        self.model.generate_text.assert_not_called()

    def test_invalid_output_and_model_errors_are_not_saved_as_text(self):
        for value in (" \n", None, Message("user", "返回类型不对")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "非空文本"):
                self.model.generate_text.return_value = value
                self.compressor.summarize(self.turn, max_tokens=80)
        self.model.generate_text.side_effect = TimeoutError("模拟超时")
        with self.assertRaises(TimeoutError):
            self.compressor.summarize(self.turn, max_tokens=80)
