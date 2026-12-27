import unittest

from agent_core.tools.bootstrap import create_default_registry
from agent_core.tools.calculator import AddCalculator, add, calculator


class CalculatorAdditionTests(unittest.TestCase):
    """验收条件：简单计算器加法实现。"""

    def test_add_returns_decimal_text_of_sum(self):
        self.assertEqual(add(a=2, b=3), "5")
        self.assertEqual(add(a=10, b=20), "30")
        self.assertEqual(add(a=123456, b=654321), "777777")

    def test_add_supports_zero_negative_and_large_integers(self):
        self.assertEqual(add(a=0, b=0), "0")
        self.assertEqual(add(a=0, b=7), "7")
        self.assertEqual(add(a=-5, b=5), "0")
        self.assertEqual(add(a=-3, b=-4), "-7")
        self.assertEqual(add(a=-10, b=3), "-7")
        self.assertEqual(add(a=10**18, b=1), str(10**18 + 1))

    def test_add_is_commutative(self):
        self.assertEqual(add(a=17, b=25), add(a=25, b=17))

    def test_add_calculator_class_and_singleton(self):
        self.assertEqual(AddCalculator()(a=1, b=2), "3")
        self.assertEqual(calculator(a=40, b=2), "42")
        self.assertEqual(AddCalculator()(a=-1, b=-1), "-2")

    def test_add_rejects_wrong_argument_names_or_counts(self):
        with self.assertRaises(ValueError):
            add(a=1)
        with self.assertRaises(ValueError):
            add(b=1)
        with self.assertRaises(ValueError):
            add(a=1, b=2, c=3)
        with self.assertRaises(ValueError):
            add(a=1, c=2)
        with self.assertRaises(ValueError):
            add()

    def test_add_rejects_non_integer_values(self):
        for bad in (1.0, 1.5, "1", None, [1], {"value": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    add(a=bad, b=1)
                with self.assertRaises(ValueError):
                    add(a=1, b=bad)

    def test_add_rejects_booleans(self):
        # bool 是 int 的子类，但加法工具只接收整数。
        for bad in (True, False):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    add(a=bad, b=1)
                with self.assertRaises(ValueError):
                    add(a=1, b=bad)

    def test_add_tool_registered_in_default_registry(self):
        registry = create_default_registry()
        self.assertIn("add", registry.tools())
        tool = registry.tools()["add"]
        self.assertEqual(tool(a=2, b=3), "5")
        self.assertEqual(tool(a=-8, b=3), "-5")
        self.assertEqual(tool(a=0, b=0), "0")


if __name__ == "__main__":
    unittest.main()
