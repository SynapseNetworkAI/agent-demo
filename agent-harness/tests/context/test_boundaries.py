"""离线验证请求模型前的消息边界。直接使用会话快照，无需模型、分词器或数据库。"""

import unittest

from agent_harness.context.summary.strategy import background
from agent_harness.context.window import boundaries
from agent_harness.contracts import Message


class BoundariesTests(unittest.TestCase):
    def test_first_question_without_system(self):
        """第一次提问时，系统指令和已完成问答都可以为空。"""
        history = (Message("user", "你好", turn_id="t1"),)
        self.assertEqual(boundaries(history), (0, 0))

    def test_multiple_system_messages_before_first_question(self):
        """系统指令不占用问答轮次，第一轮提问紧接在最后一条指令之后。"""
        history = (
            Message("system", "用中文回答。"),
            Message("system", "容量用 GB 表示。"),
            Message("user", "磁盘还有多少空间？", turn_id="t1"),
        )
        self.assertEqual(boundaries(history), (2, 2))

    def test_15_messages_with_and_without_system(self):
        """用同一段对话演示如何拼接请求，旧摘要 S1 覆盖 M1～M8。"""
        # M1～M14 是七轮问答，M15 是第八轮刚追加的提问。
        dialogue = tuple(
            Message("user" if i % 2 else "assistant", f"M{i}", turn_id=f"t{(i + 1) // 2}")
            for i in range(1, 16)
        )
        instruction = Message("system", "用中文回答，容量用 GB 表示。")
        # stop 由摘要检查点给出。它也按原始快照计数，开头多一条指令就要加 1。
        for prefix, expected_bounds, stop in (
            ((), (0, 14), 8),
            ((instruction,), (1, 15), 9),
        ):
            with self.subTest(system=bool(prefix)):
                history = prefix + dialogue
                first, current_start = boundaries(history)
                self.assertEqual((first, current_start), expected_bounds)

                # 只有 pending 参与下一次滑动窗口切分。S1 只作为背景进入请求。
                system = history[:first]
                previous = (background("S1"),)
                pending = history[stop:current_start]
                current = history[current_start:]
                input_messages = system + previous + pending + current

                self.assertEqual(system, prefix)
                self.assertEqual(pending, dialogue[8:14])  # M9～M14
                self.assertEqual(current, (dialogue[14],))  # M15
                self.assertEqual(input_messages, prefix + (background("S1"),) + dialogue[8:])

    def test_tool_results_do_not_move_current_start(self):
        """每次工具返回后再次请求模型，本轮起点始终是用户提问。"""
        history = (
            Message("system", "用中文回答。"),
            Message("user", "查磁盘", turn_id="t1"),
            Message("assistant", "{}", "c1", "disk", turn_id="t1"),
            Message("tool", "10 GB", "c1", "disk", turn_id="t1"),
            Message("assistant", "剩余 10 GB。", turn_id="t1"),
            Message("user", "再查一次磁盘和内存", turn_id="t2"),
            Message("assistant", "{}", "c2", "disk", turn_id="t2"),
            Message("tool", "9 GB", "c2", "disk", turn_id="t2"),
            Message("assistant", "{}", "c3", "memory", turn_id="t2"),
            Message("tool", "4 GB", "c3", "memory", turn_id="t2"),
        )
        for end in (6, 8, 10):
            with self.subTest(tool_pairs=(end - 6) // 2):
                self.assertEqual(boundaries(history[:end]), (1, 5))

    def test_missing_question(self):
        """空会话和只有系统指令的会话都无法定位当前提问。"""
        for history in ((), (Message("system", "用中文回答。"),)):
            with self.subTest(history=history), self.assertRaises(ValueError):
                boundaries(history)

    def test_missing_or_discontinuous_turn_id(self):
        """一轮消息要共用非空 ID，不能在其他轮次之后重新出现。"""
        for tid in (None, "", " ", "t1"):
            history = (
                Message("user", "问题一", turn_id="t1"),
                Message("assistant", "回答一", turn_id="t1"),
                Message("user", "问题二", turn_id="t2"),
                Message("assistant", "回答二", turn_id="t2"),
                Message("user", "问题三", turn_id=tid),
            )
            with self.subTest(turn_id=tid), self.assertRaises(ValueError):
                boundaries(history)

    def test_previous_turn_needs_a_final_answer(self):
        """只有当前轮允许缺少最终回答。"""
        history = (
            Message("user", "旧问题", turn_id="t1"),
            Message("user", "新问题", turn_id="t2"),
        )
        with self.assertRaises(ValueError):
            boundaries(history)

    def test_current_turn_requires_matching_tool_results(self):
        """工具尚未返回或返回了别的调用结果时，不能发起下一次模型请求。"""
        question = Message("user", "查磁盘", turn_id="t1")
        call = Message("assistant", "{}", "c1", "disk", turn_id="t1")
        wrong_result = Message("tool", "10 GB", "c2", "disk", turn_id="t1")
        for history in ((question, call), (question, call, wrong_result)):
            with self.subTest(history=history), self.assertRaises(ValueError):
                boundaries(history)


if __name__ == "__main__":
    unittest.main()
