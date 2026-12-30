"""练习 03A。手写本地 BGE 编码器，接口约定见 ingestion.Embedder。

应用在装配时读取 settings.embedding，把目录和批大小传给构造方法。
本模块不读取题集、不下载权重。依赖安装与模型准备见 infra/setup_bge.sh。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import torch
from torch.nn import functional as F

from .models import Vector

if TYPE_CHECKING:
    # 这两个类只用于类型提示，实际加载模型时再导入 Transformers。
    from transformers import PreTrainedModel, PreTrainedTokenizerBase


# 这些常量描述本练习选用的向量空间。模型文件搬家不会改变向量空间。
MODEL_ID = "BAAI/bge-small-zh-v1.5"
REVISION = "7999e1d3359715c523056ef9478215996d62a620"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class BgeEmbedder:
    """将一批中文文本编码为向量，供离线建库和在线查询共用。

    实现 space_id 和 encode 后就符合 Embedder 协议，无需显式继承。
    首次练习使用 CPU。一个实例可以连续处理多批文本，不要每次查询重新加载权重。
    """

    batch_size: int  # 每批最多处理多少条文本。
    tokenizer: PreTrainedTokenizerBase  # 文本转 Token ID，同时生成 attention_mask。
    model: PreTrainedModel  # 已切换到评估模式的编码器。
    dimension: int  # 每条向量的浮点数个数，从模型的 hidden_size 读取。
    limit: int  # 单条输入的最大 Token 数，包含特殊标记和查询指令。

    def __init__(
        self,
        model_dir: Path,
        *,
        batch_size: int = 16,
    ) -> None:
        """第一步，加载一次本地模型。先通过 BgeInitTests，再继续写 encode。

        model_dir 指向完整模型目录。只允许读取本地文件，目录错误时应暴露原因。
        batch_size 必须是正整数。直接构造时也要校验，避免调用方绕过 TOML 检查。
        """
        # 1. 先校验参数。Python 中 True 也属于 int 的子类，这里只接受正整数。
        if type(batch_size) is not int or batch_size <= 0:
            raise ValueError("batch_size 必须为正整数")
        if not model_dir.is_dir():
            raise NotADirectoryError(f"请检查 embedding.model_dir，找不到模型目录：{model_dir}")
        self.batch_size = batch_size

        # 2. 由 Auto 类根据本地配置选择具体的分词器和模型。基类本身没有完整的分词实现。
        # 两者共用同一份本地目录，保存到实例上，后续 encode 可以反复使用。
        from transformers import AutoModel, AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
        self.model = AutoModel.from_pretrained(
            model_dir,
            local_files_only=True,
            use_safetensors=True,
        )
        # 3. 切换到评估模式，关闭训练时的随机丢弃。encode 时再单独关闭梯度跟踪。
        self.model.eval()

        # 4. dimension 是每个向量的长度，limit 是每条输入最多能占用的 Token 数。
        # 两者在当前模型中恰好都是 512。输入长度要同时满足分词器和模型的位置限制。
        self.dimension = self.model.config.hidden_size
        self.limit = min(
            self.tokenizer.model_max_length,
            self.model.config.max_position_embeddings,
        )

    @property
    def space_id(self) -> str:
        """第二步，标识可直接比较的向量。检索时应与 MemoryIndex.space_id 一致。

        组合模型名、固定版本、维度、CLS 池化、L2 归一化和查询/文档指令版本。
        不包含本机路径、批大小或本次的 is_query。问题与文档必须共享同一套规则。
        修改权重或编码规则后要改变标识，并重建对应的文档向量。
        """
        # 查询指令和文档规则是一对约定。两端使用相同标识，不能按本次 is_query 分家。
        return f"{MODEL_ID}@{REVISION}:d{self.dimension}:cls:l2:q-zh-v1:doc-no-prefix-v1"

    @torch.inference_mode()
    def encode(self, texts: tuple[str, ...], *, is_query: bool) -> tuple[Vector, ...]:
        """第三步，按输入顺序返回向量。每行对应一条原始文本，单条查询也按批次传入。

        IndexBuilder 传 is_query=False，文档保留原始检索文本。
        DenseRetriever 传 is_query=True，只在查询前添加一次 QUERY_PREFIX。
        返回 Python 元组，检索层无需依赖 PyTorch。不要在这里计算排名或调用生成模型。
        """
        # 先检查原文，避免给空白查询加上指令后误判为有效输入。
        if not texts:
            return ()
        if any(not text.strip() for text in texts):
            raise ValueError("存在空白输入")

        # 查询指令也占 Token，必须在分词和长度检查之前加上。
        prefix = QUERY_PREFIX if is_query else ""
        vectors: list[Vector] = []
        for start in range(0, len(texts), self.batch_size):
            batch = [prefix + t for t in texts[start:start + self.batch_size]]

            # 多留一个位置来区分“刚好放得下”和“超长”。每批都要在推理前检查，
            # 避免只检查最后一批，或静默截掉决定答案的末尾条款。
            inputs = self.tokenizer(
                batch, padding=True, truncation=True,
                max_length=self.limit + 1, return_tensors="pt",
            )
            if inputs["input_ids"].shape[1] > self.limit:
                raise ValueError(f"从第 {start + 1} 条开始的批次超过 {self.limit} Token")

            # **inputs 同时传入 attention_mask，让模型忽略补齐位置。
            # 取每条文本最后一层的 [CLS]，形状从 [批大小, 序列长度, 维度] 变为 [批大小, 维度]。
            hidden = self.model(**inputs).last_hidden_state
            pooled = hidden[:, 0, :]
            if pooled.shape != (len(batch), self.dimension):
                raise ValueError("向量数量或维度不匹配")

            # 每行单独做 L2 归一化。零向量、NaN、无穷值都无法通过单位长度检查。
            rows = F.normalize(pooled, p=2, dim=1)
            lengths = rows.norm(dim=1)
            if not torch.allclose(lengths, torch.ones_like(lengths), atol=1e-5):
                raise ValueError("模型未返回有效的单位向量")

            # 当前批的向量按输入顺序追加。下一轮会覆盖 inputs，必须在这里保存结果。
            vectors.extend(tuple(row) for row in rows.tolist())

        # 全部批次处理完再返回，最后一批即使只有一条也会被保留。
        return tuple(vectors)
