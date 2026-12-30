"""练习 01～03。先让每一段都能定位到原文，再考虑如何建索引。"""

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Protocol

from .models import Chunk, Document, Source, Vector


class DocumentLoader:
    def load(self, source: Source) -> Document:
        """01 读取清单指定的 UTF-8 Markdown 或 TXT。

        把 CRLF、CR 统一为 LF，去掉开头的 BOM。保留正文中的空行和缩进，
        拒绝空文档与不支持的格式，读取失败要能追溯到具体文件。
        """
        # 1. 获取文档路径。
        # 文件路径及权限等元数据已经由上游清单加载器提供。
        path = source.path

        # 2. 校验当前加载器支持的文档格式。
        # 使用 lower 兼容 .MD、.TXT 等大写后缀。
        if path.suffix.lower() not in {".md", ".txt"}:
            raise ValueError(f"不支持的文档格式 {path}")

        try:
            # 3. 读取 UTF-8 文件。
            # utf-8-sig 自动去除文件开头的 BOM。
            # read_text 默认将不同系统的换行符统一为 LF。
            text = path.read_text(encoding="utf-8-sig")

        except (OSError, UnicodeDecodeError) as exc:
            # 4. 给原始异常补充文件路径，便于排查问题。
            # 保留原始异常类型和异常堆栈。
            exc.add_note(f"读取文档 {path} 失败")
            raise

        # 5. 拒绝空文档以及只包含空格、换行符的文档。
        # 仅使用 strip 判断，保留原始正文格式。
        if not text.strip():
            raise ValueError(f"文档内容为空 {path}")

        # 6. 将清洗后的正文与原始元数据封装成统一对象。
        # 后续切分器只需要处理 Document。
        return Document(
            source=source,
            text=text
        )


class Splitter(Protocol):
    """两种切分方式共享的输入输出。对照实验只替换该依赖。"""

    def split(self, doc: Document) -> tuple[Chunk, ...]: ...


@dataclass(frozen=True)
class FixedWindow:
    size: int
    overlap: int

    def split(self, doc: Document) -> tuple[Chunk, ...]:
        """02 先做固定字符窗口。要求 0 <= overlap < size，触及末尾就停止。

        记录每片的左闭右开区间。相同文档与参数重跑应生成相同编号。
        若跨越多个章节，另存覆盖范围或按章节先分段，防止错误引用。
        """
        if not 0 <= self.overlap < self.size:
            raise ValueError("要求 0 <= overlap < size")
        step = self.size - self.overlap
        text = doc.text
        n = len(text)
        start = 0
        chunks: list[Chunk] = []
        while start < n:
            end = min(start + self.size, n)
            # 4. 相同文档版本、切法和区间应得到相同编号。
            chunk_id = (
                f"{doc.source.doc_id}:{doc.source.version}:fixed-v1:"
                f"{self.size}:{self.overlap}:{start}:{end}"
            )
            # 5. 固定窗口可能跨越章节，先保留真实区间，不猜章节名。
            chunk = Chunk(
                chunk_id=chunk_id,
                source=doc.source,
                section="",
                start=start,
                end=end,
                text=text[start:end],
            )
            chunks.append(chunk)
            # 6. 先保存最后一片，再停止。否则可能丢尾片或重复切尾部。
            if end == n:
                break
            start += step

        # 7. 循环结束后统一返回。空文本对应空元组。
        return tuple(chunks)


@dataclass(frozen=True)
class SectionWindow:
    window: FixedWindow

    def split(self, doc: Document) -> tuple[Chunk, ...]:
        """02B Markdown 按二级标题，样本 TXT 按非空标题行与下一段正文分节。

        标题存入 section。超长小节再分窗，把局部字符位置转回整篇正文的位置。
        """
        if doc.source.path.suffix.lower() == ".txt":
            headings = self._txt_headings(doc.text)
        else:
            headings = self._markdown_headings(doc.text)

        # 每个标题的起点也是上一节的终点。保留原文中的标题行、空行和前言，
        # 没有标题时，整篇作为一个未命名的章节处理。
        if not headings or headings[0][0] > 0:
            headings.insert(0, (0, ""))
        headings.append((len(doc.text), ""))

        chunks: list[Chunk] = []
        for (offset, title), (stop, _) in pairwise(headings):
            # 每节从局部下标 0 重新切分，复用调用方传入的窗口大小和重叠长度。
            section_doc = Document(source=doc.source, text=doc.text[offset:stop])
            for part in self.window.split(section_doc):
                # 例如章节从全文第 86 个下标开始，局部 [3, 8) 对应全文 [89, 94)。
                # 不同章节可以同名，切片编号也要用全文位置，不能沿用局部编号。
                start = offset + part.start
                end = offset + part.end
                chunk_id = (
                    f"{doc.source.doc_id}:{doc.source.version}:section-v1:"
                    f"{self.window.size}:{self.window.overlap}:{start}:{end}"
                )
                chunks.append(replace(part, chunk_id=chunk_id, section=title,
                                      start=start, end=end))
        return tuple(chunks)

    @staticmethod
    def _markdown_headings(text: str) -> list[tuple[int, str]]:
        """只在代码围栏外识别 Markdown 二级标题，返回标题行的全文起点和标题名。"""
        headings: list[tuple[int, str]] = []
        fence = ""
        offset = 0
        for line in text.splitlines(keepends=True):
            # 围栏内的示例可能也含有 “## 标题”。结束标记必须同类且足够长。
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if marker:
                if not fence:
                    fence = marker.group(1)
                elif marker.group(1).startswith(fence) and not line[marker.end():].strip():
                    fence = ""
            elif not fence:
                heading = re.match(r"^ {0,3}##[ \t]+(\S.*)", line)
                if heading:
                    headings.append((offset, heading.group(1).strip()))
            # 换行符也占一个字符，计算偏移时不能先 strip。
            offset += len(line)
        return headings

    @staticmethod
    def _txt_headings(text: str) -> list[tuple[int, str]]:
        """按 sessions.txt 的约定，将单行标题和紧随的一个正文段落配对。"""
        # 每次匹配连续的非空行，空白行分隔段落。直接取匹配位置，避免重新拼接丢失偏移。
        paragraphs = re.finditer(r"^[ \t]*\S[^\n]*(?:\n[ \t]*\S[^\n]*)*", text, re.MULTILINE)
        headings: list[tuple[int, str]] = []
        for paragraph in paragraphs:
            title = paragraph.group()
            if "\n" in title:
                continue
            # 消费对应的正文，防止只有一行的正文被误当作下一个标题。
            if next(paragraphs, None) is not None:
                headings.append((paragraph.start(), title.strip()))
        return headings


class Embedder(Protocol):
    """本地模型或远程向量接口。向量空间须包含模型版本、维度和预处理约定。"""

    @property
    def space_id(self) -> str: ...

    def encode(self, texts: tuple[str, ...], *, is_query: bool) -> tuple[Vector, ...]:
        """批量编码，返回顺序与输入一致。允许文档和查询使用各自的前缀。"""
        ...

class IndexWriter(Protocol):
    def replace(self, *, snapshot: str, space_id: str, chunks: tuple[Chunk, ...],
                vectors: tuple[Vector, ...]) -> None:
        """03 校验数量和维度后发布完整快照。失败保留旧快照，删除文档不再出现在新版本。"""
        ...


@dataclass(frozen=True)
class IndexBuilder:
    """离线建库入口。对外只接收文档清单，不能把评测问题或标准答案一起编码。"""

    loader: DocumentLoader
    splitter: Splitter
    embedder: Embedder
    writer: IndexWriter

    def build(self, sources: tuple[Source, ...], *, snapshot: str) -> None:
        """03D 按顺序读取与切片，批量编码正文，全部校验通过后才发布快照。

        文档向量使用 is_query=False。保持切片和向量一一对应，数量不符时
        抛 ValueError，不能依靠 zip 静默截断。任一批失败时不得发布半份索引。
        """
        raise NotImplementedError("03D 构建与发布索引")
