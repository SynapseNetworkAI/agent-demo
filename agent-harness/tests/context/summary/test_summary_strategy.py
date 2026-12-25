"""SummaryStrategy.build 的离线练习。直接运行 build，不访问模型服务和真实数据库。

在 agent-harness 目录运行 python -m unittest tests.context.summary.test_summary_strategy -v。
默认每条消息计 1 个 Token，便于对照 docs/context-compressor.md 手算。
"""

import unittest
from dataclasses import replace
from unittest.mock import Mock

from agent_harness.context.summary import ContextCompressor, SummaryStrategy
from agent_harness.context.summary.strategy import background
from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import Message, Model
from agent_harness.session.store import restore_session
from agent_harness.session.summary_store import MemorySummaryStore, SummaryConflict, fingerprint


class SummaryStrategyTests(unittest.TestCase):
    def setUp(self):
        # M1～M14 为七轮完整问答，M15 为 t8 刚追加的用户问题。
        self.history = tuple(
            Message("user" if i % 2 else "assistant", f"M{i}", turn_id=f"t{(i + 1) // 2}")
            for i in range(1, 16)
        )
        self.session = restore_session("demo", self.history)
        self.store = MemorySummaryStore("test")
        self.meter = Mock(spec=TokenMeter)
        self.meter.count.side_effect = len
        self.model = Mock(spec=Model)
        self.model.meter = self.meter
        self.model.generate_text.return_value = "S2"

        # wraps 记录摘要材料，同时让真实摘要器执行参数校验和消息转换。
        compressor = ContextCompressor(self.model, input_budget=100, summary_cap=3)
        self.compressor = Mock(spec=ContextCompressor, wraps=compressor)

    def strategy(self, *, threshold=8, retain=5, tools=0):
        return SummaryStrategy(
            self.meter, self.compressor, self.store,
            threshold_tokens=threshold, retain_tokens=retain, tool_tokens=tools, summary_cap=3,
        )

    def test_first_request_below_threshold(self):
        """没有摘要时，返回原始 15 条消息，不能在开头多一个 None。"""
        result = self.strategy(threshold=20).build(self.session)
        self.assertEqual(result, self.history)
        self.compressor.summarize.assert_not_called()
        self.assertIsNone(self.store.load("demo"))

    def test_first_compression(self):
        """保留目标为 5，按完整问答只能保留 M11～M14。M15 单独保留。"""
        self.model.generate_text.return_value = "S1"
        result = self.strategy().build(self.session)

        self.compressor.summarize.assert_called_once_with(self.history[:10], max_tokens=3)
        self.assertEqual(result, (background("S1"),) + self.history[10:])
        saved = self.store.load("demo")
        self.assertIsNotNone(saved)
        self.assertEqual((saved.stop, saved.version, saved.text), (10, 1, "S1"))
        self.assertEqual(saved.digest, fingerprint(self.history[:10]))
        self.assertEqual(self.session.snapshot(), self.history)

    def test_incremental_summary_and_reuse(self):
        """TODO 5。S1 覆盖 M1～M8，只新增 M9、M10。再次构建不重复摘要或包装。"""
        self.store.save("demo", None, self.history[:8], "S1")
        # S1 + M9～M15 共 8 条，工具定义再占 1，刚好触发压缩。
        strategy = self.strategy(threshold=9, tools=1)
        first = strategy.build(self.session)
        self.assertEqual(first, (background("S2"),) + self.history[10:])
        saved = self.store.load("demo")
        self.assertEqual((saved.stop, saved.version, saved.text), (10, 2, "S2"))
        self.assertEqual(saved.digest, fingerprint(self.history[:10]))

        self.assertEqual(strategy.build(self.session), first)
        self.compressor.summarize.assert_called_once_with(
            (background("S1"),) + self.history[8:10], max_tokens=3
        )
        self.model.generate_text.assert_called_once()
        self.assertEqual(self.store.load("demo"), saved)
        self.assertEqual(self.session.snapshot(), self.history)

    def test_system_and_current_tool_pair_stay_out_of_summary(self):
        """系统指令占一个位置。本轮提问、工具调用和结果必须原样返回。"""
        system = (Message("system", "用中文回答"),)
        tools = (
            Message("assistant", "{}", "c1", "disk", turn_id="t8"),
            Message("tool", "10 GB", "c1", "disk", turn_id="t8"),
        )
        history = system + self.history + tools
        session = restore_session("demo", history)
        self.store.save("demo", None, history[:9], "S1")
        result = self.strategy(threshold=10).build(session)

        self.assertEqual(result, system + (background("S2"),) + self.history[10:] + tools)
        self.assertEqual(self.store.load("demo").stop, 11)
        self.compressor.summarize.assert_called_once_with(
            (background("S1"),) + self.history[8:10], max_tokens=3
        )
        self.assertEqual(session.snapshot(), history)

    def test_reuse_with_current_tool_pair(self):
        """低于阈值时，复用 S1，并保留本轮刚追加的工具请求和结果。"""
        pair = (
            Message("assistant", "{}", "c1", "disk", turn_id="t8"),
            Message("tool", "10 GB", "c1", "disk", turn_id="t8"),
        )
        for message in pair:
            self.session.append(message)
        old = self.store.save("demo", None, self.history[:8], "S1")
        result = self.strategy(threshold=11).build(self.session)
        self.assertEqual(result, (background("S1"),) + self.history[8:] + pair)
        self.compressor.summarize.assert_not_called()
        self.assertEqual(self.store.load("demo"), old)
        self.assertEqual(self.session.snapshot(), self.history + pair)

    def test_reuse_below_threshold_counts_visible_messages_once(self):
        """TODO 2。只计量本次可见的 8 条消息，已覆盖的 M1～M8 不再计入。"""
        self.store.save("demo", None, self.history[:8], "S1")
        self.strategy(threshold=9).build(self.session)
        self.meter.count.assert_called_once_with((background("S1"),) + self.history[8:])

    def test_rejects_changed_prefix(self):
        """TODO 1。即使消息数量相同，原文变了也不能复用旧摘要。"""
        original = (replace(self.history[0], text="旧问题"),) + self.history[1:8]
        old = self.store.save("demo", None, original, "S1")
        with self.assertRaises(SummaryConflict):
            self.strategy(threshold=20).build(self.session)
        self.compressor.summarize.assert_not_called()
        self.assertEqual(self.store.load("demo"), old)

    def test_rejects_stop_inside_completed_turn(self):
        """TODO 1。stop=7 的指纹正确，但它把 M7 的提问与 M8 的回答拆开了。"""
        self.store.save("demo", None, self.history[:7], "S1")
        with self.assertRaises(SummaryConflict):
            self.strategy(threshold=20).build(self.session)
        self.compressor.summarize.assert_not_called()

    def test_rejects_stop_covering_current_question(self):
        """TODO 1。检查点最多到 M14，不能跳过正在处理的 M15。"""
        self.store.save("demo", None, self.history, "S1")
        with self.assertRaises(SummaryConflict):
            self.strategy(threshold=20).build(self.session)
        self.compressor.summarize.assert_not_called()

    def test_current_turn_alone_exceeds_budget(self):
        """TODO 3。当前轮 3 条加工具定义 6 已经超过 8，压缩历史也没有用。"""
        old = self.store.save("demo", None, self.history[:8], "S1")
        self.session.append(Message("assistant", "{}", "c1", "disk", turn_id="t8"))
        self.session.append(Message("tool", "10 GB", "c1", "disk", turn_id="t8"))
        with self.assertRaises(ValueError):
            self.strategy(tools=6).build(self.session)
        self.compressor.summarize.assert_not_called()
        self.assertEqual(self.store.load("demo"), old)

    def test_summary_must_shrink_after_adding_background_label(self):
        """TODO 4。S1、M9、M10 共 3 个单位。带标签的 S2 也占 3，未节省空间。"""
        old = self.store.save("demo", None, self.history[:8], "S1")
        self.meter.count.side_effect = lambda messages: sum(
            3 if m == background("S2") else 1 for m in messages
        )
        with self.assertRaises(ValueError):
            self.strategy().build(self.session)
        self.model.generate_text.assert_called_once()
        self.assertEqual(self.store.load("demo"), old)

    def test_exact_limit_with_nothing_to_compress(self):
        """TODO 6。S1、M15 和 6 个工具 Token 刚好等于 8，无需再生成摘要。"""
        old = self.store.save("demo", None, self.history[:14], "S1")
        result = self.strategy(tools=6).build(self.session)
        self.assertEqual(result, (background("S1"), self.history[-1]))
        self.compressor.summarize.assert_not_called()
        self.assertEqual(self.store.load("demo"), old)

    def test_over_limit_with_nothing_to_compress(self):
        """TODO 6。与上一例只差 1 个工具 Token，不能静默丢掉旧摘要或当前提问。"""
        old = self.store.save("demo", None, self.history[:14], "S1")
        with self.assertRaises(ValueError):
            self.strategy(tools=7).build(self.session)
        self.compressor.summarize.assert_not_called()
        self.assertEqual(self.store.load("demo"), old)

    def test_compressed_request_exactly_fits(self):
        """TODO 6。新摘要 1 + 近期原文 4 + 当前提问 1 + 工具 1 = 7，允许保存。"""
        self.store.save("demo", None, self.history[:8], "S1")
        result = self.strategy(threshold=7, tools=1).build(self.session)
        self.assertEqual(result, (background("S2"),) + self.history[10:])
        self.assertEqual(self.store.load("demo").stop, 10)

    def test_final_request_over_limit_keeps_old_checkpoint(self):
        """TODO 6。即使近期原文全部移出，新摘要 2 + 当前提问 1 + 工具 6 仍超过 8。"""
        old = self.store.save("demo", None, self.history[:8], "S1")
        self.meter.count.side_effect = lambda messages: sum(
            2 if m == background("S2") else 1 for m in messages
        )
        with self.assertRaises(ValueError):
            self.strategy(retain=1, tools=6).build(self.session)
        self.model.generate_text.assert_called_once()
        self.assertEqual(self.store.load("demo"), old)
        self.assertEqual(self.session.snapshot(), self.history)

    def test_summary_timeout_keeps_old_checkpoint(self):
        """模型请求失败时，调用方应能用原来的 S1 和完整历史重试。"""
        old = self.store.save("demo", None, self.history[:8], "S1")
        self.model.generate_text.side_effect = TimeoutError("模拟摘要超时")
        with self.assertRaises(TimeoutError):
            self.strategy().build(self.session)
        self.assertEqual(self.store.load("demo"), old)
        self.assertEqual(self.session.snapshot(), self.history)


if __name__ == "__main__":
    unittest.main()
