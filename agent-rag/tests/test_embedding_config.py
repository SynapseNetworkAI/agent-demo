"""默认回归只检查配置。即使机器上没有模型、Transformers 或 PyTorch 也应通过。"""

import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_rag.lab import load_lab, load_settings, read_settings


ROOT = Path(__file__).resolve().parents[1]


class EmbeddingConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.file = self.root / "config" / "application.toml"
        self.file.parent.mkdir()
        self.file.write_bytes((ROOT / "config/application.toml").read_bytes())
        self.data = tomllib.loads(self.file.read_text(encoding="utf-8"))

    def test_relative_path_is_based_on_rag_root(self):
        """从其他工作目录启动也应定位到传入的项目根目录，首次安装前无须已有权重。"""
        self.data["embedding"] = {"model_dir": "data/本地模型", "batch_size": 3}
        cfg = read_settings(self.data, root=self.root).embedding
        self.assertEqual(cfg.model_dir, self.root / "data/本地模型")
        self.assertEqual(cfg.batch_size, 3)
        self.assertFalse(cfg.model_dir.exists())

    def test_external_model_directories(self):
        """模型可以放在项目外部，支持本机绝对路径和用户主目录缩写。"""
        for directory in (str(self.root.parent / "models"), "~/shared/bge"):
            with self.subTest(directory=directory):
                self.data["embedding"]["model_dir"] = directory
                cfg = read_settings(self.data, root=self.root).embedding
                self.assertEqual(cfg.model_dir, Path(directory).expanduser().resolve())

    def test_settings_do_not_require_corpus(self):
        """准备模型只读配置，不应为了取得路径加载示例文件、题目或标准答案。"""
        cfg = load_settings(self.root).embedding
        self.assertTrue(cfg.model_dir.is_absolute())
        self.assertFalse((self.root / "examples").exists())
        self.assertEqual(load_settings(ROOT).embedding, load_lab(ROOT).settings.embedding)

    def test_invalid_settings_fail_before_model_loading(self):
        """空目录会误指向工程根目录，非法批大小会导致分批循环出错，应尽早拒绝。"""
        for key, value in [("model_dir", "  "), ("model_dir", 1), ("batch_size", 0),
                           ("batch_size", -1), ("batch_size", True), ("batch_size", 1.5)]:
            with self.subTest(key=key, value=value):
                data = {**self.data, "embedding": {**self.data["embedding"], key: value}}
                with self.assertRaisesRegex(ValueError, f"embedding[.]{key}"):
                    read_settings(data, root=self.root)
