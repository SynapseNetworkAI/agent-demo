"""验证摘要检查点的原文指纹。格式约定见 docs/context-compressor.md 第 3 节。"""

import hashlib
import unittest
from dataclasses import replace

from agent_harness.contracts import Message
from agent_harness.session.summary_store import fingerprint


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        # 一轮完整的工具问答。检查点也要覆盖开头的系统消息。
        self.history = (
            Message("system", "请用中文回答"),
            Message("user", "磁盘还剩多少？", turn_id="t1"),
            Message("assistant", "{}", call_id="c1", tool_name="disk",
                    raw_message='{"role":"assistant","id":"a1"}', turn_id="t1"),
            Message("tool", "10 GB", call_id="c1", tool_name="disk", turn_id="t1"),
            Message("assistant", "还剩 10 GB。", turn_id="t1"),
        )

    def test_empty_history(self):
        """空历史也有确定的指纹，对应 JSON 空数组。"""
        self.assertEqual(fingerprint(()), hashlib.sha256(b"[]").hexdigest())

    def test_unicode_matches_documented_format(self):
        """用固定样例核对中文、换行、字段顺序、空值和 UTF-8 编码。"""
        messages = (Message("user", "查看磁盘\n📁", turn_id="t1"),)
        # 手写预期 JSON，避免测试和被测函数共用同一段序列化逻辑。
        expected_json = (
            r'[{"call_id":null,"raw_message":null,"role":"user","text":"查看磁盘\n📁",'
            r'"tool_name":null,"turn_id":"t1"}]'
        )
        expected = hashlib.sha256(expected_json.encode("utf-8")).hexdigest()
        self.assertEqual(fingerprint(messages), expected)

    def test_restored_messages_have_same_fingerprint(self):
        """模拟恢复会话。即使重新创建了每个 Message，内容相同就能复用摘要。"""
        restored = tuple(replace(message) for message in self.history)
        self.assertEqual(fingerprint(self.history), fingerprint(restored))

    def test_each_message_field_matters(self):
        """每次只改工具请求中的一个字段，便于定位遗漏的字段。"""
        original = fingerprint(self.history)
        changes = {
            "role": "tool",
            "text": '{"path":"/"}',
            "call_id": "c2",
            "tool_name": "other_disk",
            "raw_message": '{"role":"assistant","id":"a2"}',
            "turn_id": "t2",
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                changed = replace(self.history[2], **{field: value})
                history = self.history[:2] + (changed,) + self.history[3:]
                self.assertNotEqual(fingerprint(history), original)

    def test_order_matters(self):
        """相同的两轮问答，交换先后顺序后不能复用原摘要。"""
        first = self.history[1:]
        second = (Message("user", "你好", turn_id="t2"),
                  Message("assistant", "你好！", turn_id="t2"))
        self.assertNotEqual(fingerprint(first + second), fingerprint(second + first))

    def test_old_prefix_survives_new_turn(self):
        """新增问题后，按旧 stop 切片仍能核对当时的原文。"""
        stop = len(self.history)
        saved = fingerprint(self.history)
        extended = self.history + (Message("user", "现在呢？", turn_id="t2"),)
        self.assertEqual(fingerprint(extended[:stop]), saved)
        self.assertNotEqual(fingerprint(extended), saved)

    def test_replaced_system_or_tool_text_invalidates_checkpoint(self):
        """消息条数和最后一句都没变，系统指令或工具结果被改过也要能发现。"""
        saved = fingerprint(self.history)
        for index, text in ((0, "请用英文回答"), (3, "20 GB")):
            with self.subTest(role=self.history[index].role):
                changed = list(self.history)
                changed[index] = replace(changed[index], text=text)
                self.assertNotEqual(fingerprint(tuple(changed)), saved)


if __name__ == "__main__":
    unittest.main()
