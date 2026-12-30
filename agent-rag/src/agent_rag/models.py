"""沿一条请求传递的不可变数据。元数据随切片保留，便于权限校验和原文回查。"""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str             # 身份系统提供，不能取自问题、文档或模型生成的参数。
    groups: frozenset[str]  # 包含该用户可读的组。教学数据中 ops 用户也有 public。


@dataclass(frozen=True, slots=True)
class Source:
    doc_id: str       # 文档的稳定标识，不随切片策略改变。
    version: str      # 内容或访问权限改变时生成新版本。
    path: Path        # 已由装载层限制在教学语料目录下。
    title: str
    tenant: str
    group: str        # 第一版每篇文档属于一个可读组。
    updated_at: str   # ISO 日期，用于展示和排查更新问题。


@dataclass(frozen=True, slots=True)
class Document:
    source: Source
    text: str = field(repr=False)  # 清洗后的正文。起止位置都相对于这一份文本。


@dataclass(frozen=True, slots=True)
class Chunk:
    chunk_id: str    # 在同一快照内唯一。至少区分文档、版本、切法与起点。
    source: Source
    section: str     # 人工评测使用 doc_id#section，切片长短变化仍可比较。
    start: int       # 从 0 开始，含起点。
    end: int         # 不含终点，text 应等于 document.text[start:end]。
    text: str = field(repr=False)
    page: int | None = None  # PDF 扩展。无法定位时不能编造页码。


@dataclass(frozen=True, slots=True)
class Query:
    trace_id: str    # 一次提问下的改写与多轮检索共享追踪号。
    text: str = field(repr=False)
    scope: Scope
    snapshot: str    # 固定本轮实验的索引版本，防止检索和引用跨版本。


@dataclass(frozen=True, slots=True)
class Hit:
    chunk: Chunk
    score: float  # 仅在同一检索器内比较。排名由返回元组的先后表示。


Hits = tuple[Hit, ...]
Vector = tuple[float, ...]


class Outcome(StrEnum):
    ANSWERED = "answered"
    INSUFFICIENT = "insufficient"  # 权限内证据不足。超时、接口故障另外抛出。


@dataclass(frozen=True, slots=True)
class Answer:
    outcome: Outcome
    text: str = field(repr=False)
    citations: tuple[str, ...]  # 已核实的 chunk_id，由程序映射回来源、章节与位置。
