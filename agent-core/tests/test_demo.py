import unittest

from agent_core.contracts import Answer, Call, Message
from agent_core.demo import DemoModel, add
from agent_core.engine import run


class DemoTests(unittest.TestCase):
    def test_first_decision(self):
        # 第一轮只检查调用请求，包括工具名、调用 ID 和原始参数。
        decision = DemoModel().decide((Message("user", "2 + 3 等于多少？"),))
        self.assertEqual(decision, Call("c1", "add", '{"a":2,"b":3}'))

    def test_observation(self):
        result = add(a=2, b=3)
        # 手动模拟引擎回写结果，使用第一轮的 c1 关联请求。
        reply = DemoModel().decide((Message("tool", result, "c1", "add"),))
        self.assertEqual(reply, Answer("结果是 5"))

    def test_invalid_number(self):
        # 防止 Python 把 True 当作整数 1 参与加法。
        with self.assertRaises(ValueError):
            add(a=True, b=3)

    @unittest.skip("写完 run 后删除这一行，执行端到端验收")
    def test_run(self):
        # 两步分别用于请求加法和读取结果，执行加法本身不额外计步。
        self.assertEqual(run("2 + 3 等于多少？", DemoModel(), {"add": add}, max_steps=2),
                         "结果是 5")
