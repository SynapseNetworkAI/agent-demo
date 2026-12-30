"""对照“银行”和“步行”，从二维手算到本地 BGE。运行时加 --bge 可核对真实权重。"""

import argparse
import math
from pathlib import Path

import torch
from torch.nn import functional as F


def toy_example() -> None:
    """只保留两个位置、一个头。所有数字均为教学设定，两组输入共用投影矩阵。"""
    # 每行是一个字的输入向量。两次都把“行”放在下标 1，只有首字变化。
    x_bank = torch.tensor([[2., 1.], [1., 1.]])
    x_walk = torch.tensor([[1., 2.], [1., 1.]])
    wq = torch.tensor([[0., 1.], [1., 0.]])
    wk = torch.tensor([[1., 1.], [0., 1.]])
    wv = torch.tensor([[2., -1.], [-1., 2.]])

    for word, x in (("银行", x_bank), ("步行", x_walk)):
        # @ 表示矩阵乘法。每个字都用同一组参数算出自己的 q、k、v。
        q = x @ wq
        k = x @ wk
        v = x @ wv

        # 第 i 行第 j 列表示位置 i 的查询和位置 j 的键有多匹配。
        dots = q @ k.T
        scores = dots / math.sqrt(k.shape[-1])
        weights = scores.softmax(dim=-1)  # 每一行分别归一化。
        output = weights @ v  # 第 i 行是位置 i 收到的信息。

        print(f"\n{word} · 二维单头")
        for name, matrix in (("X", x), ("Q", q), ("K", k), ("V", v),
                             ("点积", dots), ("缩放", scores), ("权重", weights), ("输出", output)):
            print(name, matrix, sep="\n")
        print("只看“行”这一行", output[1])
        torch.testing.assert_close(output, F.scaled_dot_product_attention(q, k, v))

        # 对照实验。屏蔽第 0 列代表不允许读取首字，只有“行”自己可读。
        # 不能把分数设成 0，因为 exp(0) = 1，仍会分到权重。
        masked = scores.clone()
        masked[:, 0] = -torch.inf
        without_first = masked.softmax(dim=-1) @ v
        print("屏蔽首字后“行”的输出", without_first[1])
        torch.testing.assert_close(without_first[1], torch.tensor([1., 1.]))


@torch.inference_mode()
def bge_example() -> None:
    """离线复算 BGE 第一层的全部注意力头，并和模型自身的计算结果对照。"""
    from transformers import AutoModel, AutoTokenizer
    from agent_rag.lab import load_settings

    root = Path(__file__).resolve().parents[1]
    model_dir = load_settings(root).embedding.model_dir
    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    model = AutoModel.from_pretrained(
        model_dir, local_files_only=True, use_safetensors=True, attn_implementation="eager"
    ).eval()

    # 这是两条独立序列。BGE 自动加入 [CLS] 和 [SEP]，“行”的下标变成 2。
    words = ["银行", "步行"]
    inputs = tokenizer(words, return_tensors="pt")
    tokens = [tokenizer.convert_ids_to_tokens(row.tolist()) for row in inputs.input_ids]
    if tokens != [["[CLS]", w[0], "行", "[SEP]"] for w in words]:
        raise ValueError(f"分词结果不适用于本实验，请检查本地 BGE 模型。实际词元为 {tokens}")
    result = model(**inputs, output_hidden_states=True, output_attentions=True)
    x = result.hidden_states[0]  # 词元、位置、句段嵌入相加并归一化后的第一层输入。
    attn = model.encoder.layer[0].attention.self
    batch, length, width = x.shape
    heads = model.config.num_attention_heads
    d = width // heads

    def project(linear: torch.nn.Linear) -> torch.Tensor:
        # PyTorch 把线性层的权重存成 [输出维度, 输入维度]，所以取转置。
        projected = x @ linear.weight.T + linear.bias
        # [2, 4, 512] → [2, 4, 8, 64] → [2, 8, 4, 64]，每个头独立计算。
        return projected.reshape(batch, length, heads, d).transpose(1, 2)

    q = project(attn.query)
    k = project(attn.key)
    v = project(attn.value)
    # 两条输入均为 4 个有效位置，双向编码时无需屏蔽任何一列。
    scores = (q @ k.transpose(-2, -1)) / math.sqrt(d)
    weights = scores.softmax(dim=-1)
    output = weights @ v

    # 检验一：逐项核对模型给出的全部注意力权重，再对照合并各头后的结果。
    torch.testing.assert_close(weights, result.attentions[0])
    joined = output.transpose(1, 2).reshape(batch, length, width)
    torch.testing.assert_close(joined, attn(x)[0])

    # 检验二：两个“行”在第一层投影时完全相同，读取上下文后才发生分化。
    for name, matrix in (("Q", q), ("K", k), ("V", v)):
        torch.testing.assert_close(matrix[0, :, 2], matrix[1, :, 2], rtol=0, atol=0)
        print(f"两个“行”的 {name} 完全相同，第 1 个头前 4 维", matrix[0, 0, 2, :4])
    assert not torch.allclose(joined[0, 2], joined[1, 2]), "读取不同首字后，两个输出应该不同"
    for i, word in enumerate(words):
        print(word, tokens[i])
        print("第 1 个头，“行”的缩放分数", scores[i, 0, 2])
        print("第 1 个头，“行”的注意力", weights[i, 0, 2])
        print("第 1 个头，“行”的输出前 4 维", output[i, 0, 2, :4])

    # 检验三：直接让模型屏蔽“银”或“步”。首字是唯一不同的输入位置。
    masked = inputs.attention_mask.clone()
    masked[:, 1] = 0
    blocked = model(**{**inputs, "attention_mask": masked})
    torch.testing.assert_close(blocked.last_hidden_state[0, 2], blocked.last_hidden_state[1, 2])
    for index, hidden in enumerate(result.hidden_states):
        similarity = F.cosine_similarity(hidden[0, 2], hidden[1, 2], dim=0)
        print(f"第 {index} 层（0 为输入）两个“行”的余弦相似度 {similarity.item():.4f}")
    print("已核对注意力权重和合并输出。屏蔽首字后，两个“行”的最终表示一致。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bge", action="store_true", help="继续用本地 BGE 验证计算过程")
    args = parser.parse_args()
    torch.set_printoptions(precision=4, sci_mode=False)
    toy_example()
    if args.bge:
        bge_example()
