"""已实现的教学脚手架。仅校验配置与练习清单，不替你完成索引、检索和生成。"""

import csv
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .evaluation import Example
from .models import Scope, Source


@dataclass(frozen=True)
class EmbeddingSettings:
    """本地编码器的运行参数。只解析路径，普通清单检查无需安装模型。"""

    model_dir: Path  # 供分词器和模型共用的绝对目录，避免依赖 PyCharm 的工作目录。
    batch_size: int  # 每批文本的最大条数，与模型的 Token 上限分开。


@dataclass(frozen=True)
class Settings:
    snapshot: str
    size: int
    overlap: int
    top_k: int
    candidates: int
    rrf_k: int
    profile: str
    max_searches: int
    timeout_ms: int
    embedding: EmbeddingSettings


@dataclass(frozen=True)
class Lab:
    settings: Settings
    sources: tuple[Source, ...]
    examples: tuple[Example, ...]


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_settings(data: dict, *, root: Path) -> Settings:
    """读取算法参数。实际问答只用配置，不允许将离线题集或参考答案加载到生成链路。"""
    embedding = data["embedding"]
    directory = embedding.get("model_dir")
    batch_size = embedding.get("batch_size")
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError("embedding.model_dir 必须是非空目录路径")
    # TOML 的 true 解析为 bool，Python 又把 bool 视为 int 的子类，需单独排除。
    if type(batch_size) is not int or batch_size <= 0:
        raise ValueError("embedding.batch_size 必须是正整数")
    # 绝对路径会覆盖左侧的 root。下载前目录可以尚不存在。
    model_dir = (root / Path(directory).expanduser()).resolve()
    cfg = Settings(snapshot=data["corpus"]["snapshot"], **data["chunk"],
                   **data["retrieval"], **data["agent"],
                   embedding=EmbeddingSettings(model_dir, batch_size))
    if not 0 <= cfg.overlap < cfg.size or not 0 < cfg.top_k <= cfg.candidates:
        raise ValueError("检查切片窗口、重叠长度与检索数量")
    if min(cfg.max_searches, cfg.timeout_ms, cfg.rrf_k) <= 0:
        raise ValueError("检查搜索上限、时限与 RRF 参数")
    return cfg


def load_settings(root: Path) -> Settings:
    """供模型准备和独立编码实验使用，只读 TOML，不打开语料或评测答案。"""
    with (root / "config/application.toml").open("rb") as stream:
        return read_settings(tomllib.load(stream), root=root)


def load_lab(root: Path) -> Lab:
    """按项目路径打开配置。清单与问题分开读取，建索引时只传 sources。"""
    with (root / "config/application.toml").open("rb") as stream:
        data = tomllib.load(stream)
    corpus = data["corpus"]
    cfg = read_settings(data, root=root)

    manifest = root / corpus["manifest"]
    folder = (manifest.parent / "corpus").resolve()
    sources = {}
    for row in _rows(manifest):
        path = (manifest.parent / row.pop("path")).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            raise ValueError(f"语料路径不合法或文件不存在 {path}")
        source = Source(path=path, **row)
        if source.doc_id in sources:
            raise ValueError(f"文档编号重复 {source.doc_id}")
        sources[source.doc_id] = source

    cases = {}
    for row in _rows(root / corpus["questions"]):
        key = row["id"]
        if key in cases or row["answerable"] not in ("yes", "no"):
            raise ValueError(f"题号重复或标签非法 {key}")
        # 单租户教学集。正式接口的 Scope 必须来自认证结果。
        scope = Scope("lab", frozenset({"public", row["group"]}))
        gold = frozenset(row["evidence"].split("|")) if row["evidence"] else frozenset()
        answerable = row["answerable"] == "yes"
        if bool(gold) != answerable:
            raise ValueError(f"标准证据与可回答标签不一致 {key}")
        for ref in gold:
            doc_id, _, section = ref.partition("#")
            source = sources[doc_id]
            if source.tenant != scope.tenant or source.group not in scope.groups:
                raise ValueError(f"标准证据越权 {key}")
            lines = source.path.read_text(encoding="utf-8-sig").splitlines()
            if not section or not {section, "## " + section}.intersection(lines):
                raise ValueError(f"章节不存在 {key} {ref}")
        cases[key] = Example(key, scope, row["question"], answerable, gold, row["expected"])
    if not sources or not cases:
        raise ValueError("教学清单不能为空")
    return Lab(cfg, tuple(sources.values()), tuple(cases.values()))
