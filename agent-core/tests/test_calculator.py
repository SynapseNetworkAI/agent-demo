"""验证简单计算器实现：整数加法、参数校验及工具注册。"""

import unittest

from agent_core.contracts import Tool
from agent_core.tools import AddCalculator, Calculator, SimpleCalculator
from agent_core.tools.bootstrap import create_default_registry
from agent_core.tools.calculator import add


class CalculatorTests(unittest.TestCase):
    def test_simple_calculator_adds_two_integers(self):
        calculator = SimpleCalculator()
        self.assertEqual(calculator(a=2, b=3), "5")
        self.assertIsInstance(calculator(a=2, b=3), str)

    def test_add_calculator_alias_has_same_behavior(self):
        self.assertIs(AddCalculator, SimpleCalculator)
        self.assertEqual(AddCalculator()(a=10, b=20), "30")

    def test_module_level_add_function_delegates_to_calculator(self):
        self.assertEqual(add(a=7, b=8), "15")
        self.assertIsInstance(add(a=-1, b=1), str)

    def test_addition_supports_zero_negative_and_large_integers(self):
        cases = [
            (0, 0, "0"),
            (0, 5, "5"),
            (-3, 5, "2"),
            (-3, -5, "-8"),
            (2**100, 1, str(2**100 + 1)),
        ]
        for a, b, expected in cases:
            with self.subTest(a=a, b=b):
                self.assertEqual(SimpleCalculator()(a=a, b=b), expected)
                self.assertEqual(add(a=b, b=a), expected)

    def test_missing_or_extra_arguments_are_rejected(self):
        invalid_calls = [
            {},
            {"a": 1},
            {"b": 1},
            {"a": 1, "b": 2, "c": 3},
        ]
        for arguments in invalid_calls:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                SimpleCalculator()(**arguments)

    def test_non_integer_arguments_are_rejected(self):
        invalid_values = [1.5, "2", None, [], {}, object()]
        for value in invalid_values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                SimpleCalculator()(a=value, b=1)
            with self.subTest(value=value, position="b"), self.assertRaises(ValueError):
                SimpleCalculator()(a=1, b=value)

    def test_boolean_arguments_are_rejected_instead_of_coerced(self):
        for value in (True, False):
            with self.subTest(value=value), self.assertRaises(ValueError):
                SimpleCalculator()(a=value, b=2)
            with self.subTest(value=value, position="b"), self.assertRaises(ValueError):
                SimpleCalculator()(a=2, b=value)

    def test_calculator_classes_are_exported_and_usable_as_tool(self):
        for calculator_type in (Calculator, SimpleCalculator, AddCalculator):
            with self.subTest(calculator_type=calculator_type):
                tool: Tool = calculator_type()
                self.assertEqual(tool(a=4, b=6), "10")

    def test_default_registry_registers_add_calculator(self):
        registry = create_default_registry()
        tools = registry.tools()
        self.assertIn("add", tools)
        self.assertEqual(tools["add"](a=11, b=31), "42")

        schema = next(
            item
            for item in registry.schemas()
            if item["function"]["name"] == "add"
        )["function"]
        self.assertEqual(schema["parameters"]["required"], ["a", "b"])
        self.assertEqual(schema["parameters"]["properties"]["a"]["type"], "integer")
        self.assertEqual(schema["parameters"]["properties"]["b"]["type"], "integer")

    def test_registered_add_tool_accepts_decoded_json_arguments(self):
        import json

        registry = create_default_registry()
        arguments = json.loads('{"a": 2, "b": 3}')
        self.assertEqual(registry.tools()["add"](**arguments), "5")
