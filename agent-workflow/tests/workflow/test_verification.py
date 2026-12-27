"""P0 回归。只运行本测试在临时目录写出的短脚本，不加载开发者的项目和实际任务。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from uuid import uuid4

from agent_workflow.adapters.verification import _RUNNER, interpret, loader_diagnosis
from agent_workflow.workflow.domain.entities import VerificationReport, Verdict


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.added = []

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        if file.name.startswith("test_"):
            self.added.append(path)

    def evaluate(self):
        result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", _RUNNER, "", *self.added],
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=10)
        return interpret(result.returncode, result.stdout)

    def test_nearest_project_with_or_without_tests_package(self):
        """同仓库多个子项目使用同名模块时，各自加载最近项目的源码，tests 有无初始化文件均可运行。"""
        # AG-3 的 tests 没有 __init__.py。另两个子项目都有同名 tests.test_add，
        # 必须逐项目加载，不能复用上个项目缓存的 tests 包或被测模块。
        self.write("pyproject.toml", "[tool.uv.workspace]\n")
        for number, name in enumerate(("first", "second", "third")):
            self.write(f"{name}/pyproject.toml", "[project]\n")
            self.write(f"{name}/src/calculator/__init__.py", f"VALUE = {number}")
            if number:
                self.write(f"{name}/tests/__init__.py", "")
            self.write(f"{name}/tests/test_add.py",
                       "import unittest, calculator\nclass Add(unittest.TestCase):\n"
                       f"    def test_value(self): self.assertEqual(calculator.VALUE, {number})\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.PASS, checks)
        self.assertIn("3 项新增", checks[0].label)

    def test_import_failure_is_not_a_business_failure(self):
        """测试文件缺少依赖而无法导入时报告验收未完成，提示模块名且隐藏本机路径。"""
        self.write("service/tests/test_add.py", "import not_installed_for_test\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.INCONCLUSIVE)
        self.assertIn("test_add", checks[0].label)
        self.assertIn("ModuleNotFoundError", checks[0].label)
        self.assertIn("not_installed_for_test", checks[0].label)
        self.assertNotIn(str(self.root), checks[0].label)

    def test_real_assertion_is_a_business_failure_without_raw_message(self):
        """已运行的业务断言失败时判定验收失败，只展示用例和异常类型，不返回私有断言文本。"""
        self.write("test_add.py", "import unittest\nclass Add(unittest.TestCase):\n"
                   "    def test_sum(self): self.fail('private text: /Users/person/test')\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.FAIL)
        self.assertIn("test_sum", checks[0].label)
        self.assertIn("AssertionError", checks[0].label)
        self.assertNotIn("private", checks[0].label)

    def test_missing_dependency_takes_precedence_over_incomplete_suite(self):
        """同一批次既有断言失败又有缺失依赖时，优先报告验收环境问题，避免误触发代码修复。"""
        self.write("test_one.py", "import unittest\nclass T(unittest.TestCase):\n"
                   "    def test_one(self): self.fail()\n")
        self.write("test_two.py", "import not_installed_for_test\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.INCONCLUSIVE)
        self.assertIn("ModuleNotFoundError", checks[0].label)

    def test_error_in_executed_calculation_is_not_an_import_problem(self):
        """测试已成功加载但计算时发生除零错误，应判为业务失败并指明异常类型。"""
        self.write("test_add.py", "import unittest\nclass Add(unittest.TestCase):\n"
                   "    def test_sum(self): return 1 / 0\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.FAIL)
        self.assertIn("ZeroDivisionError", checks[0].label)

    def test_skips_do_not_prove_new_tests_ran(self):
        """新增用例全部跳过时即使进程正常退出，也不能认定本任务验收通过。"""
        self.write("test_skip.py", "import unittest\nclass Skip(unittest.TestCase):\n"
                   "    @unittest.skip('pending')\n    def test_sum(self): pass\n")
        verdict, checks = self.evaluate()
        self.assertEqual(verdict, Verdict.INCONCLUSIVE)
        self.assertIn("未运行有效的新增测试", checks[0].label)

    def test_old_diagnosis_reads_only_the_matching_evidence_and_never_returns_the_log(self):
        """诊断旧报告时只从匹配候选提交的证据中提取缺失包名，证据无效则回退到通用提示。"""
        key = str(uuid4())
        report = VerificationReport(report_id=key, run_id=3, candidate_sha="a" * 40,
                                    verdict=Verdict.FAIL, checks=(), created_at=1000,
                                    evidence_ref=f"evidence:{key}")
        path = self.root / "evidence" / "3" / f"{key}.json"
        path.parent.mkdir(parents=True)
        for sha in ("b" * 40, report.candidate_sha):
            path.write_text(json.dumps({"sha": sha, "output": "private\nModuleNotFoundError: No module named 'agent_core'\n"}))
            hint = loader_diagnosis(self.root, report)
            self.assertNotIn("private", hint)
            self.assertEqual("agent_core" in hint, sha == report.candidate_sha)
        path.write_text("bad json")
        self.assertIn("加载失败", loader_diagnosis(self.root, report))

    def test_bad_summary_or_no_new_tests_never_pass(self):
        """摘要无法解析、计数矛盾或没有实际新增用例时，退出码为零也不能放行。"""
        valid = {"count": 1, "added": 1, "errors": [], "failed": []}
        for data in (None, {}, valid | {"added": 0}, valid | {"added": 2},
                     valid | {"count": True}, valid | {"failed": "bad"}, valid | {"errors": [[]]}):
            with self.subTest(data=data):
                self.assertEqual(interpret(0, json.dumps(data))[0], Verdict.INCONCLUSIVE)
        self.assertEqual(interpret(0, "not json")[0], Verdict.INCONCLUSIVE)
