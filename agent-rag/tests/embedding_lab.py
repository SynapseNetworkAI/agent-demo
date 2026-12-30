"""练习 03A 的行为测试。按阶段显式运行，未手写的方法会抛出 NotImplementedError。

先运行 ./agent-rag/infra/setup_bge.sh 同步工作区根目录 .venv 并准备权重，再按教程选择测试类。
初始化测试模拟加载器，不下载权重。真实模型测试使用配置指定的本地 BGE。
"""

import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_rag.embeddings import BgeEmbedder, MODEL_ID, QUERY_PREFIX, REVISION
from agent_rag.lab import load_settings
from agent_rag.retrieval import cosine


ROOT = Path(__file__).resolve().parents[1]


class BgeInitTests(unittest.TestCase):
    """先写 __init__。模拟分词器和模型，单独验证资源加载和上限选择。"""

    def test_load_local_resources_once(self):
        """小模型的维度和长度刻意取不同值，防止把真实模型的两个 512 写死。"""
        with TemporaryDirectory() as tmp, \
                patch("transformers.AutoTokenizer.from_pretrained") as tokenizer, \
                patch("transformers.AutoModel.from_pretrained") as model:
            tokenizer.return_value.model_max_length = 128
            model.return_value.config.hidden_size = 16
            model.return_value.config.max_position_embeddings = 64
            # 与 PyTorch 一样，eval() 切换模式后返回同一个模型。
            model.return_value.eval.return_value = model.return_value
            enc = BgeEmbedder(Path(tmp), batch_size=3)

            for loader in (tokenizer, model):
                loader.assert_called_once()
                self.assertEqual(Path(loader.call_args.args[0]), Path(tmp))
                self.assertIs(loader.call_args.kwargs.get("local_files_only"), True)
            model.return_value.eval.assert_called_once_with()
            self.assertIs(enc.tokenizer, tokenizer.return_value)
            self.assertIs(enc.model, model.return_value)
            self.assertEqual((enc.batch_size, enc.dimension, enc.limit), (3, 16, 64))

    def test_invalid_batch_before_loading(self):
        """即使调用者跳过了配置校验，批大小不合法时也不应加载模型。"""
        with patch("transformers.AutoTokenizer.from_pretrained") as tokenizer, \
                patch("transformers.AutoModel.from_pretrained") as model:
            for value in (0, -1, True, 1.5):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    BgeEmbedder(ROOT, batch_size=value)
            tokenizer.assert_not_called()
            model.assert_not_called()


class BgeTests(unittest.TestCase):
    """再写 space_id 和 encode。用同一份本地权重检验真实编码行为。"""

    @classmethod
    def setUpClass(cls):
        cfg = load_settings(ROOT).embedding
        # 所有用例共用一次加载。特意把批大小设为 2，让三条输入跨过批次边界。
        cls.enc = BgeEmbedder(cfg.model_dir, batch_size=2)

    def test_local_model(self):
        """验证本地权重、分词器与 PyTorch 能协作推理。完成初始化后即可跑，不依赖 encode。"""
        import torch

        self.assertFalse(self.enc.model.training)
        self.assertEqual((self.enc.dimension, self.enc.limit), (512, 512))
        inputs = self.enc.tokenizer(["北京住宿标准为500元每天。"], return_tensors="pt")
        with torch.inference_mode():
            hidden = self.enc.model(**inputs).last_hidden_state
        # 每个输入 Token 都有一个 512 维向量，模型输出不能包含 NaN 或无穷大。
        self.assertEqual(tuple(hidden.shape), (*inputs["input_ids"].shape, 512))
        self.assertTrue(torch.isfinite(hidden).all().item())

    def test_space_id(self):
        """索引标识应能区分模型与权重版本，同时保持稳定。"""
        space = self.enc.space_id
        self.assertIsInstance(space, str)
        self.assertIn(MODEL_ID, space)
        self.assertIn(REVISION, space)
        self.assertIn(str(self.enc.dimension), space)
        self.assertEqual(self.enc.space_id, space)

    def test_batch_matches_single(self):
        """三条长短不同的文本分两批编码，末条不能丢，填充和批次不能改变顺序或方向。"""
        texts = ("考勤", "北京住宿标准为500元每天。", "休假制度")
        vectors = self.enc.encode(texts, is_query=False)
        self.assertIsInstance(vectors, tuple)
        self.assertEqual(len(vectors), len(texts))
        for text, vector in zip(texts, vectors, strict=True):
            with self.subTest(text=text):
                self.assertIsInstance(vector, tuple)
                self.assertEqual(len(vector), 512)
                self.assertTrue(all(isinstance(x, float) and math.isfinite(x) for x in vector))
                self.assertAlmostEqual(math.hypot(*vector), 1., places=5)
                single, = self.enc.encode((text,), is_query=False)
                self.assertAlmostEqual(cosine(single, vector), 1., places=5)

    def test_query_instruction(self):
        """查询自动添加一次指令，结果应等于手工加一次指令再走文档分支。"""
        question = "哪个编号标识真实调用？"
        query, = self.enc.encode((question,), is_query=True)
        manual, = self.enc.encode((QUERY_PREFIX + question,), is_query=False)
        self.assertAlmostEqual(cosine(query, manual), 1., places=5)

    def test_empty_and_blank(self):
        """无文档时直接返回空元组。批内出现空白输入要报错，避免跳过一行造成索引错位。"""
        self.assertEqual(self.enc.encode((), is_query=False), ())
        for texts in [("",), ("考勤", " \n", "休假")]:
            with self.subTest(texts=texts), self.assertRaises(ValueError):
                self.enc.encode(texts, is_query=True)

    def test_limits(self):
        """当前词表中每个“北”占一个位置。正文能放下的边界文本，加查询指令后可能越界。"""
        text = "北" * 510  # 加上 CLS 与 SEP 正好 512 个位置。
        self.assertEqual(len(self.enc.encode((text,), is_query=False)), 1)
        with self.assertRaises(ValueError):
            self.enc.encode(("短文本", text + "北"), is_query=False)
        with self.assertRaises(ValueError):
            self.enc.encode((text,), is_query=True)

    def test_oversized_first_batch_stops_before_inference(self):
        """首批超长、末批正常时，不能跳过首批校验，只返回末批的向量。"""
        # batch_size 为 2。第二条加上 CLS 和 SEP 后超过上限，第一批就应停止。
        texts = ("考勤", "北" * 511, "休假")
        with patch.object(self.enc.model, "forward", wraps=self.enc.model.forward) as forward:
            with self.assertRaises(ValueError):
                self.enc.encode(texts, is_query=False)
            forward.assert_not_called()

    def test_retrieve_beijing_hotel(self):
        """复现教程的检索问题。比较相对名次，避免把某台机器的浮点数当作精确答案。"""
        docs = ("每天上午9点上班。", "北京住宿标准为500元每天。", "工作满一年享受5天年假。")
        vectors = self.enc.encode(docs, is_query=False)
        query, = self.enc.encode(("去北京出差，酒店可以报销多少钱？",), is_query=True)
        scores = [cosine(query, v) for v in vectors]
        self.assertGreater(scores[1], max(scores[0], scores[2]))
