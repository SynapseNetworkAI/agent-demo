"""练习 01、02。先读失败断言，再进入对应方法实现。"""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from agent_rag.ingestion import DocumentLoader, FixedWindow, IndexBuilder, SectionWindow
from agent_rag.lab import load_lab
from agent_rag.models import Chunk, Document

SOURCE = load_lab(Path(__file__).resolve().parents[1]).sources[0]


class LoaderTests(unittest.TestCase):
    def test_read(self):
        """清洗换行符和 BOM 后，保留代码缩进与段落，保留原来源。"""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.md"
            path.write_bytes("\ufeff## 领取\r\n\r\n    claim\r".encode())
            source = replace(SOURCE, path=path)
            doc = DocumentLoader().load(source)
            self.assertEqual(doc.source, source)
            self.assertEqual(doc.text, "## 领取\n\n    claim\n")

    def test_reject_empty(self):
        """空正文不能进入向量库，否则会产生无法解释的命中。"""
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.txt"
            path.write_text(" \n", encoding="utf-8")
            with self.assertRaises(ValueError):
                DocumentLoader().load(replace(SOURCE, path=path))


class ChunkTests(unittest.TestCase):
    def test_offsets(self):
        """长度 5、重叠 2。最后一片到达文末后停止，不能重复产生尾片。"""
        doc = Document(SOURCE, "0123456789")
        window = FixedWindow(5, 2)
        chunks = window.split(doc)
        self.assertEqual([(c.start, c.end) for c in chunks], [(0, 5), (3, 8), (6, 10)])
        self.assertEqual([c.text for c in chunks], ["01234", "34567", "6789"])
        self.assertEqual(len({c.chunk_id for c in chunks}), 3)
        self.assertEqual(window.split(doc), chunks)

    def test_reject_stalled_window(self):
        """重叠与窗口一样大时无法前进，必须在循环前拒绝。"""
        with self.assertRaises(ValueError):
            FixedWindow(5, 5).split(Document(SOURCE, "123456"))

    def test_fixed_window_boundaries(self):
        """空文本、整窗结尾和步长为 1 时，都不能补出一片重复的尾巴。"""
        for text, size, overlap, expected in (
            ("", 5, 2, []),
            ("abc", 5, 2, [(0, 3)]),
            ("abcde", 5, 2, [(0, 5)]),
            ("abcdefgh", 5, 2, [(0, 5), (3, 8)]),
            ("abcdef", 5, 4, [(0, 5), (1, 6)]),
            ("甲乙\n丙丁", 3, 0, [(0, 3), (3, 5)]),
        ):
            with self.subTest(text=text, size=size, overlap=overlap):
                chunks = FixedWindow(size, overlap).split(Document(SOURCE, text))
                self.assertEqual([(c.start, c.end) for c in chunks], expected)
                self.assertEqual([c.text for c in chunks], [text[a:b] for a, b in expected])

    def test_section_uses_document_offsets(self):
        """截取第二节时位置仍基于整篇原文，便于前端高亮证据。"""
        doc = Document(SOURCE, "## 甲\n\n内容一\n\n## 乙\n\n内容二")
        chunks = SectionWindow(FixedWindow(20, 0)).split(doc)
        print(chunks)
        self.assertEqual([c.section for c in chunks], ["甲", "乙"])
        self.assertIn("内容二", chunks[1].text)
        for chunk in chunks:
            self.assertEqual(chunk.text, doc.text[chunk.start:chunk.end])

    def test_repeated_sections_restart_overlap_and_keep_unique_ids(self):
        """标题和正文重复时按位置区分。重叠只能发生在本节内，不能串到下一节。"""
        section = "## 甲\n\n一二三四五六七八九十\n"
        doc = Document(SOURCE, section * 2)
        splitter = SectionWindow(FixedWindow(10, 2))
        chunks = splitter.split(doc)
        n = len(section)
        self.assertEqual([(c.start, c.end) for c in chunks],
                         [(0, 10), (8, n), (n, n + 10), (n + 8, 2 * n)])
        self.assertEqual(len({c.chunk_id for c in chunks}), len(chunks))
        self.assertEqual(splitter.split(doc), chunks)
        for chunk in chunks:
            self.assertEqual(chunk.section, "甲")
            self.assertEqual(chunk.source, SOURCE)
            self.assertEqual(chunk.text, doc.text[chunk.start:chunk.end])

    def test_markdown_keeps_preamble_and_nested_headings(self):
        """标题前的说明保留为空章节，三级标题仍归属于上一个二级标题。"""
        text = "# 文档\n前言\n\n## 规则\n正文\n### 示例\n示例内容\n"
        chunks = SectionWindow(FixedWindow(100, 0)).split(Document(SOURCE, text))
        self.assertEqual([c.section for c in chunks], ["", "规则"])
        self.assertEqual("".join(c.text for c in chunks), text)

    def test_markdown_ignores_heading_inside_fence(self):
        """代码示例中的二级标题不能把真实章节拆开，围栏结束后继续识别标题。"""
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                text = f"## 语法\n{fence}md\n## 示例\n{fence}\n## 总结\n正文"
                chunks = SectionWindow(FixedWindow(100, 0)).split(Document(SOURCE, text))
                self.assertEqual([c.section for c in chunks], ["语法", "总结"])
                self.assertEqual(chunks[1].start, text.index("## 总结"))

    def test_txt_pairs_title_with_multiline_body(self):
        """样本 TXT 的单行标题配下一段正文，正文换行和空白分隔行不改变全文偏移。"""
        source = replace(SOURCE, path=Path("sessions.txt"))
        text = "会话绑定\n\n第一行\n第二行\n  \n执行编号\n\n再次调用\n"
        chunks = SectionWindow(FixedWindow(100, 0)).split(Document(source, text))
        self.assertEqual([c.section for c in chunks], ["会话绑定", "执行编号"])
        self.assertEqual(chunks[1].start, text.index("执行编号"))
        self.assertEqual("".join(c.text for c in chunks), text)

    def test_without_heading_uses_unnamed_windows(self):
        """没有标题的文档也能切分，不把正文首行猜成标题。"""
        for path in (Path("plain.md"), Path("plain.txt")):
            with self.subTest(path=path):
                doc = Document(replace(SOURCE, path=path), "普通正文")
                chunks = SectionWindow(FixedWindow(3, 1)).split(doc)
                self.assertEqual([(c.section, c.text) for c in chunks],
                                 [("", "普通正"), ("", "正文")])


class IndexTests(unittest.TestCase):
    def test_incomplete_batch_does_not_replace_index(self):
        """模型少返回一个向量时，阻止半成品覆盖上一版可用索引。"""
        loader, splitter, encoder, writer = Mock(), Mock(), Mock(), Mock()
        loader.load.return_value = Document(SOURCE, "甲乙")
        splitter.split.return_value = (
            Chunk("one", SOURCE, "测试", 0, 1, "甲"),
            Chunk("two", SOURCE, "测试", 1, 2, "乙"),
        )
        encoder.encode.return_value = ((1., 0.),)
        builder = IndexBuilder(loader, splitter, encoder, writer)
        with self.assertRaises(ValueError):
            builder.build((SOURCE,), snapshot="v2")
        writer.replace.assert_not_called()
