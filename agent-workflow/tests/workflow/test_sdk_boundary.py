"""用应用实际配置和公共工厂检查依赖方向。测试不读取登录态，不投递真实任务。"""

import ast
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_workflow.bootstrap import create_executor
from agent_workflow.config import Backend, CodexProfile, DeepSeekProfile, load_settings
from agent_workflow.workflow.execution.executor import HarnessExecutor

ROOT = Path(__file__).resolve().parents[3]


class BoundaryTests(unittest.TestCase):
    def test_imports_follow_dependency_direction(self):
        """业务代码不可绕过公共库直接调供应商，公共库也不能依赖业务应用。"""
        vendors = {"deepseek_harness", "openai_codex", "agent_harness"}
        applications = {"agent_workflow", "agent_rag"}
        for package, forbidden in (
            ("agent-workflow", vendors | {"agent_rag"}),
            ("agent-rag", vendors | {"agent_workflow"}),
            ("agent-harness", applications),
        ):
            for source in (ROOT / package / "src").rglob("*.py"):
                for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.Import):
                        names = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                        names = [node.module]
                    else:
                        continue
                    for name in names:
                        self.assertNotIn(name.split(".")[0], forbidden, f"{source}:{node.lineno}")

    def test_profile_selection_is_lazy_and_separates_credentials(self):
        """读配置不加载可选 SDK、不创建数据目录。新后端不能与 DeepSeek 混用登录目录。"""
        with tempfile.TemporaryDirectory() as directory:
            settings = self.config(Path(directory))
            ds = settings.profile("ds")
            codex = settings.profile()
            self.assertIsInstance(ds, DeepSeekProfile)
            self.assertIsInstance(codex, CodexProfile)
            self.assertEqual(codex.backend, Backend.CODEX)
            self.assertEqual(codex.home_root, settings.data_root / "codex")
            self.assertNotEqual(codex.home_root, ds.home_root)
            self.assertFalse(codex.allow_workspace)
            self.assertFalse(settings.data_root.exists())

    @unittest.skipUnless(find_spec("openai_codex"), "需要 codex 可选依赖")
    def test_codex_uses_same_executor_and_preclaim_probe(self):
        """接入第三种后端仍用同一执行器。领取前只检查认证和模型名，失败时不创建线程。"""
        with tempfile.TemporaryDirectory() as directory, patch(
                "agent_harness_sdk.providers.codex.AsyncCodex", autospec=True) as create:
            settings = self.config(Path(directory))
            executor = create_executor(settings, settings.profile(), lambda: 100)
            self.assertIsInstance(executor, HarnessExecutor)
            executor.initialize()
            sdk = create.return_value
            sdk.account.return_value = SimpleNamespace(requires_openai_auth=True, account=None)
            self.assertFalse(executor.health_check().healthy)
            sdk.models.assert_not_awaited()
            sdk.account.return_value.account = object()
            sdk.models.return_value = SimpleNamespace(data=[SimpleNamespace(model="other")])
            self.assertFalse(executor.health_check().healthy)
            sdk.models.return_value.data[0].model = "demo"
            self.assertTrue(executor.health_check().healthy)
            sdk.thread_start.assert_not_awaited()
            sdk.thread_resume.assert_not_awaited()
            self.assertFalse(settings.database.exists())

    @staticmethod
    def config(root):
        path = root / "config.toml"
        path.write_text("""
[workflow]
data_root = "data"
[harness]
default_profile = "code"
[harness.profiles.ds]
backend = "deepseek_harness"
model = "demo"
request_timeout_seconds = 5
[harness.profiles.code]
backend = "codex"
model = "demo"
request_timeout_seconds = 5
""", encoding="utf-8")
        return load_settings(path)
