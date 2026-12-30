# 练习 03A · 手写 Embedder.encode() 和 cosine()

[上一节 · 固定窗口](fixed-window.md) · [青禾银行问答全流程](qinghe-bank-rag.md) · [检索实验与逐题复盘](labs/embedding-evaluation.md) · [项目首页](../README.md) · [八周计划](learning-plan.md)

用户问“去北京出差，酒店可以报销多少钱？”一份资料写着“北京住宿标准为500元每天。”模型怎么知道“酒店”和“住宿”有关？再把资料换成“北京住宿不允许报销。”，为什么它依然可能排得很靠前？

**文本之间的关系由模型在训练中学习，余弦只计算两个向量的方向有多接近。** 在本节的中文模型实验里，“北京住宿允许报销。”与“北京住宿不允许报销。”的余弦高达 **0.9105**。两句所谈的主题很接近，结论却相反。检索负责找出值得阅读的证据，判断能否报销要继续核对条件和原文。

## 本节学完能做什么

| 想回答的问题 | 学习入口 | 验收目标 |
| --- | --- | --- |
| 一句话如何变成 512 个浮点数 | [从文本到向量](#从文本到向量) | 解释 Token ID、隐藏状态、池化和归一化 |
| 为什么方向能表示相关性 | [训练如何改变方向](#训练如何改变方向) | 解释正负样本怎样影响排序，以及高分的局限 |
| 如何自己算相似度 | [手写余弦相似度](#手写余弦相似度) | 通过现有测试，能手算和定位异常 |
| 方法写在哪个类，如何接真实模型 | [实现本地编码器](#实现本地编码器) | 文档和查询可批量编码，数量、顺序、维度稳定 |
| 如何观察模型内部 | [在调试器里观察编码](#在调试器里观察编码) | 观察“银行”和“步行”中的“行”如何改变 |
| 是否应该把标题放进向量 | [三组检索实验](labs/embedding-evaluation.md) | 用同一批题比较召回、排名、权限和 Token 开销 |

先手算和写 `cosine`，只需要 Python 标准库。第二阶段用工作区根目录的 `.venv` 加载一个预训练的中文向量模型，自己写查询准备、分词、前向计算、池化、归一化和结果校验。模型权重使用已有训练成果。本节不用生成模型，不需要 DeepSeek API Key。

## 在项目中找到入口

```mermaid
flowchart TD
    D["离线 · DocumentLoader 与 SectionWindow"] --> C["Chunk 原文、章节、文档标题"]
    C --> T["准备检索文本，保留原文和区间"]
    T --> E["encode 文档批次，is_query=False"]
    E --> I["同一快照保存 Chunk 与向量的对应关系"]
    Q["在线 · Query 问题、身份、快照"] --> P["encode 查询，is_query=True"]
    Q --> V["检查快照、租户、访问组"]
    I --> V
    P --> S["核对 space_id 和维度"]
    V --> S
    S --> F["cosine 逐条算授权片段的分数"]
    F --> K["按分数倒序取 Top-K"]
    K --> A["回查原文，交给回答器或 Agent 补查"]
    style E fill:#185c9d,color:#fff
    style P fill:#185c9d,color:#fff
    style F fill:#17634d,color:#fff
```

| 在哪里 | 要做什么 |
| --- | --- |
| [models.py](../src/agent_rag/models.py) | `Vector = tuple[float, ...]`。单条结果是浮点数元组，批量结果是元组套元组 |
| [ingestion.py](../src/agent_rag/ingestion.py) | 保留 `Embedder(Protocol)` 的接口。`IndexBuilder.build` 以后会调用它编码文档 |
| [embeddings.py](../src/agent_rag/embeddings.py) | 先验证 `__init__`，再依次手写 `space_id` 和 `encode` |
| [retrieval.py](../src/agent_rag/retrieval.py) | 已有 `cosine`。下一步的 `DenseRetriever.search` 将负责编码查询、过滤和排名 |
| [retrieval_lab.py](../tests/retrieval_lab.py) | 已有 `test_cosine`。权限与 RRF 属于后续练习，分开运行 |

先读一遍接口，尤其注意 `*` 后的参数必须显式写出名称。

```python
def encode(self, texts: tuple[str, ...], *, is_query: bool) -> tuple[Vector, ...]:
    ...
```

```python
# 两条文档输入，返回两个向量。第 i 个向量要和第 i 个片段对应。
vectors = embedder.encode(("考勤制度", "差旅制度"), is_query=False)

# 一条查询也按批次传入。括号里的逗号表示只有一个元素的元组。
query_vectors = embedder.encode(("酒店能报销多少钱？",), is_query=True)
query_vector = query_vectors[0]
```

`Protocol` 描述调用方需要的能力。具体类提供相同的属性和方法后，就能作为 `Embedder` 传给建库和检索组件，不必显式继承。可对照 [Python 的结构化类型说明](https://docs.python.org/zh-cn/3.12/library/typing.html#typing.Protocol)。

## 从文本到向量

本节选用 [北京智源研究院 BAAI 的 bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)。查看这份模型的 [网络配置](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/7999e1d3359715c523056ef9478215996d62a620/config.json) 和 [池化配置](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/7999e1d3359715c523056ef9478215996d62a620/1_Pooling/config.json)，可以找到 4 层编码器、8 个注意力头、512 维隐藏状态和 CLS 池化。下面的数字只对应这个固定版本。

```mermaid
flowchart TD
    A["北京住宿标准为500元每天。"] --> B["Tokenizer 切成 12 个正文 Token"]
    B --> C["添加 CLS 和 SEP，共 14 个位置"]
    C --> D["词元、位置和类型嵌入，生成 14 行 × 512 列"]
    D --> E["4 层 Transformer 编码器交换上下文信息"]
    E --> F["最后一层仍为 14 行 × 512 列"]
    F --> G["CLS 池化，只取第 0 行"]
    G --> H["L2 归一化，得到一个 512 维向量"]
```

### 第一步　Tokenizer 把字符串变成编号

本机对这句话实际分词后得到以下结果。

```text
正文      北京住宿标准为500元每天。
词元      北  京  住  宿  标  准  为  500  元  每  天  。
加标记    [CLS] 北 京 住 宿 标 准 为 500 元 每 天 。 [SEP]
编号      101 1266 776 857 2162 3403 1114 711 8195 1039 3680 1921 511 102
```

`500` 在这个例子中占一个 Token。字符数、分词后的序列长度、向量维数是三个不同的量。Token ID 用来查词表，不能根据 ID 的差值判断两个词有多接近。

### 第二步　从参数表取出初始向量

把模型里的词元嵌入想象成一个大矩阵，每一行保存训练得到的一组数。这个版本有 21,128 行，每行 512 维。“北”对应第 1266 号词元，先查出那一行。BERT 还会结合位置、句段类型信息，并做层归一化等处理。

```text
编号 1266 ──→ 词元嵌入矩阵的第 1266 行 ──┐
所在位置 ──→ 对应的位置向量             ├──→ 当前位置的初始表示
句段编号 ──→ 对应的类型向量             ┘
```

此时“银行”和“步行”里的“行”处在相同位置、句段也相同，所以初始表示可以相同。后面模型才会把它前面的“银”或“步”等线索考虑进去。参见 Devlin 等人的 [BERT 原论文](https://arxiv.org/abs/1810.04805v2)。

对照[英文原版](BERT-2018-1810.04805v2-en.pdf)第 5 页图 2 和[中文研读译本](BERT-2018-1810.04805v2-zh-CN.pdf)第 4 页，找出三个向量相加的位置。再读英文第 4 页脚注 6 和中文第 18 页，比较 BERT 的下一句预测与 [BGE 的对比学习](https://huggingface.co/BAAI/bge-small-zh-v1.5)分别如何训练首位表示。

### 第三步　Transformer 让每个位置看到上下文

先用[“银行”和“步行”手算 Q、K、V](labs/qkv-attention.md)，再运行 [Python 对照实验](../examples/qkv_attention.py)。只改首字，观察“行”的查询向量、匹配分数和输出分别在哪一步发生变化。

对照 [Transformer 英文原版](Transformer-2017-1706.03762v7-en.pdf)第 4 页图 2 和公式（1），阅读[中文研读译本](Transformer-2017-1706.03762v7-zh-CN.pdf)第 4～6 页。第 17 页可以手算一个注意力头，第 18 页可以在本地 BGE 中分别打印“银行”和“步行”里“行”的注意力权重和各层表示的余弦相似度。前者描述一个位置从哪些位置聚合信息，后者衡量两个表示的方向有多接近。

每层的自注意力把各位置的表示投影成三组向量。Q 代表当前位置要找的线索，K 用于匹配，V 携带被聚合的信息。对某个注意力头，核心计算可以简写成下面的式子。

```text
权重 = softmax(Q × Kᵀ / √dₖ + mask)
输出 = 权重 × V
```

这里的 Q、K、V 是编码器内部的矩阵。外层的 `Query` 是用户的一次提问。模型同时在编码文档和编码问题时使用自注意力。`attention_mask` 让补齐到相同长度的无效位置不参与有效注意力分配。多头结果融合后，还会经过残差连接、归一化和前馈网络。细节见 [Attention Is All You Need](https://arxiv.org/abs/1706.03762)。

### 第四步　从一组 Token 向量得到一个文本向量

模型最后一层返回的 `last_hidden_state` 有三个轴。`B` 是一批文本的条数，`T` 是本批补齐后的序列长度，`D` 是隐藏维度。

| 运行时表达式 | 一条住宿标准的形状 | 含义 |
| --- | --- | --- |
| `inputs["input_ids"]` | `[1, 14]` | 每行一条文本 |
| `inputs["attention_mask"]` | `[1, 14]` | 有效位置为 1，填充位置为 0 |
| `hidden` | `[1, 14, 512]` | 每个 Token 一个上下文向量 |
| `hidden[:, 0, :]` | `[1, 512]` | 每条文本取第 0 个位置，即最终的 CLS 表示 |
| `vectors[0]` | 长度为 512 的元组 | 一个可交给 `cosine` 的向量 |

`hidden[:, 0, :]` 依次表示所有文本、第 0 个 Token、全部维度。写成 `hidden[0]` 只会取第一条文本的所有 Token。`[CLS]` 能代表整句，与模型的训练目标和池化方式有关。换用均值池化的模型时，要按其说明对有效 Token 求平均，排除填充。不要直接套用这个位置。见 [BGE 的推理说明](https://huggingface.co/BAAI/bge-small-zh-v1.5#using-huggingface-transformers)。

### 第五步　将每条向量的长度缩放到 1

对于 `(3, 4)`，长度为 `√(3² + 4²) = 5`，除以 5 得到 `(0.6, 0.8)`。向量的方向保留，长度变成 1。这叫 L2 归一化。查询和文档都已经单位化时，点积就等于余弦相似度。通用 `cosine` 仍要处理测试里没有单位化的向量。

## 训练如何改变方向

假设训练数据中反复出现类似的匹配关系。

| 角色 | 教学示例 | 希望的行为 |
| --- | --- | --- |
| 查询 q | 去北京出差，酒店可以报销多少钱？ | 找到适用的标准 |
| 正样本 d+ | 北京住宿标准为500元每天。 | 排在前面 |
| 普通负样本 | 每天上午9点上班。 | 排在后面 |
| 困难负样本 | 上海住宿标准为600元每天。 | 主题相近但城市不对，应该排在北京条款之后 |

这是为了说明原理构造的样本。常见的对比学习会提高正确配对的相对得分。令 `s` 表示相似度，`τ` 表示控制分数差异的温度，一种简化的训练目标如下。

```text
                      exp(s(q, d+) / τ)
P(选中正样本) = ──────────────────────────────────
                对所有候选 j 求和 exp(s(q, dⱼ) / τ)

损失 = -log P(选中正样本)
```

预测偏向错误段落时，训练过程通过梯度更新编码器参数。大量匹配和不匹配的例子让某些语义关系体现在向量方向上。**推理时调用 `encode` 直接使用已训练的参数，不会因为把员工手册加入索引就重新训练模型。** 参考 [BGE 的 C-Pack 论文](https://arxiv.org/abs/2309.07597) 与 [SimCSE 对比学习论文](https://arxiv.org/abs/2104.08821)。

这也解释了三个边界。

- 余弦本身不懂“酒店”和“住宿”。换成随机向量，数学仍然正确，排名却没有可靠的语义依据。
- 高分表示模型认为两段文本在当前任务下接近。高分的旧条款、否定句、其他城市的规则仍可能答错问题。
- 同样是 512 维，两个独立训练的模型也可能使用不同坐标系。先核对 `space_id`，再算相似度。更换模型权重后要重建文档向量。

## 手写余弦相似度

### 用二维向量算一遍

给定两个非零向量，余弦等于它们的点积除以两个模长的乘积。

```text
a · b = a₁b₁ + a₂b₂ + … + aₙbₙ
‖a‖   = √(a₁² + a₂² + … + aₙ²)
cos(a, b) = (a · b) / (‖a‖ × ‖b‖)
```

取 `a = (3, 4)`、`b = (4, 3)`。点积是 `3×4 + 4×3 = 24`，两个长度都是 5，所以余弦是 `24/25 = 0.96`。把 b 放大 10 倍，分子和分母同时放大 10 倍，余弦不变。公式可对照 [scikit-learn 的余弦相似度定义](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.pairwise.cosine_similarity.html)。

| 左向量 | 右向量 | 方向关系 | 结果 |
| --- | --- | --- | ---: |
| `(1, 0)` | `(5, 0)` | 同向 | 1 |
| `(1, 0)` | `(1, 1)` | 相差 45° | 约 0.7071 |
| `(1, 0)` | `(0, 2)` | 垂直 | 0 |
| `(1, 0)` | `(-2, 0)` | 反向 | −1 |
| `(1, 0)` | `(0, 0)` | 零向量没有方向 | 本项目抛出 `ValueError` |

数学上的反向不等于语言中的否定。`0.96` 也不能解释为“有 96% 的概率答对”。本节用它比较同一问题下候选片段的相对次序，不预设通用阈值。

### 先跑一条测试

以下终端命令从仓库根目录 `agent-demo` 执行。按 [README](../README.md#现在能跑什么) 准备过基础环境就可以先做这一步。

```bash
./agent-rag/infra/test.sh tests.retrieval_lab.RetrievalTests.test_cosine
```

第一次如果遇到 `NotImplementedError: 03A 余弦相似度`，说明已经执行到待手写的方法。先自己写下维度检查、模长、归一化和点积，完成后再对照下面的实现。

<details>
<summary>展开参考代码 · 在 retrieval.py 手写 cosine 和私有辅助函数</summary>

保留文件里已有的 `Vector` 导入。`import math` 放在文件顶部。把下面两个函数放在原 `cosine` 的位置，其余练习保持原样。

```python
import math


def _unit(values: Vector) -> Vector:
    """把非零向量缩放为长度 1，保留方向。"""
    if not values or not all(math.isfinite(x) for x in values):
        raise ValueError("向量不能为空，所有分量都必须有限")

    # 先按最大绝对值缩放，避免极大值平方溢出或极小值平方变成 0。
    scale = max(abs(x) for x in values)
    if scale == 0:
        raise ValueError("零向量没有方向")
    scaled = tuple(x / scale for x in values)
    length = math.hypot(*scaled)
    return tuple(x / length for x in scaled)


def cosine(left: Vector, right: Vector) -> float:
    """计算两个非零向量的夹角余弦。调用前还须核对向量空间。"""
    if len(left) != len(right):
        raise ValueError("向量维度不一致")

    # 单位向量的点积就是余弦值。strict=True 防止维度不同时 zip 悄悄截短。
    a = _unit(left)
    b = _unit(right)
    score = math.fsum(x * y for x, y in zip(a, b, strict=True))

    # 浮点舍入可能让结果略超出数学区间。
    return max(-1.0, min(1.0, score))
```

`math.hypot(*scaled)` 把元组拆成多个参数来计算欧氏长度。`math.fsum` 减少浮点求和误差。先对每一边分别除以最大的绝对分量，可以让非常大或非常小的非零向量也稳定计算。这个正的缩放因子在归一化中会约掉。见 [Python math 文档](https://docs.python.org/zh-cn/3.12/library/math.html#math.hypot)。

</details>

再运行同一条测试。随后用以下脚本对照手算结果和原有测试之外的边界。

```bash
PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
import math
from agent_rag.retrieval import cosine

a, b = (3., 4.), (4., 3.)
assert math.isclose(cosine(a, b), 0.96)
assert math.isclose(cosine(a, b), cosine(b, a))
assert math.isclose(cosine(a, (40., 30.)), 0.96)
assert math.isclose(cosine((1e308, 1e308), (1e-308, 1e-308)), 1.0)
for invalid in [(), (1.,), (0., 0.), (math.inf, 1.), (math.nan, 1.)]:
    try:
        cosine(a, invalid)
    except ValueError:
        continue
    raise AssertionError(f"未拦截非法向量 {invalid}")
print("余弦检查通过")
PY
```

## 实现本地编码器

### 准备本地模型与解释器

从仓库根目录 `agent-demo` 执行。RAG 与 [local-harness](../../local-harness/pyproject.toml) 共用 `.venv/bin/python` 和 Transformers 5。终端、PyCharm、启动脚本与测试脚本使用同一套依赖。

```bash
./agent-rag/infra/setup_bge.sh
.venv/bin/python -B - <<'PY'
import sys
import torch
import transformers

print(sys.executable)
print("PyTorch", torch.__version__, "Transformers", transformers.__version__)
PY
```

[准备脚本](../infra/setup_bge.sh) 分两步执行。

1. **同步 Python 依赖。** [agent-rag/pyproject.toml](../pyproject.toml) 声明依赖范围，根目录 [uv.lock](../../uv.lock) 锁定实际版本。本次用 Python 3.12、PyTorch 2.8.0 和 Transformers 5.15.1 验证。`uv sync --locked --package agent-rag --no-dev --inexact --python 3.12` 只同步本练习需要的包，保留其他成员已安装的额外依赖。参见 [uv 工作区](https://docs.astral.sh/uv/concepts/projects/workspaces/) 和 [uv 锁定与同步](https://docs.astral.sh/uv/concepts/projects/sync/)。
2. **准备模型文件。** 脚本按配置读取模型目录，用 [Hugging Face snapshot_download](https://huggingface.co/docs/huggingface_hub/en/guides/download) 下载[固定版本](https://huggingface.co/BAAI/bge-small-zh-v1.5/tree/7999e1d3359715c523056ef9478215996d62a620)的 `config.json`、`tokenizer.json`、`tokenizer_config.json`、`special_tokens_map.json`、`vocab.txt` 和 `model.safetensors`。权重约 96 MB，首次运行需要网络或已有缓存。六个文件都存在且非空时跳过下载。重建 Python 环境后仍可复用原有权重。

**PyCharm 调试。** 在项目设置和测试运行配置中都选择上面 `sys.executable` 打印的解释器。若安装前已经打开 Python Console 或调试进程，先停止再重新运行。即使测试使用 `patch("transformers.AutoModel.from_pretrained")`，模拟前也要先读取这个属性。当前解释器缺少 PyTorch 时，这一步就可能报错。参见 [Transformers 安装说明](https://huggingface.co/docs/transformers/en/installation)。

### 把路径交给应用配置

[application.toml](../config/application.toml) 的 `[embedding]` 决定本机路径和批大小。不同机器可以共用相对路径。模型目录应专供这一版本使用，切换权重时请另选目录，并核对 `MODEL_ID`、`REVISION` 和索引的 `space_id`。

```toml
[embedding]
model_dir = "data/models/bge-small-zh-v1.5"
batch_size = 16
```

[load_settings](../src/agent_rag/lab.py) 按 `agent-rag` 根目录解析相对路径，也可传绝对路径或 `~/`。准备脚本、运行时与练习共用同一套解析规则。配置只保存轻量参数，读取时不会导入模型、下载文件或读取题库。编码器只接收解析好的构造参数。

```bash
# 只检查配置和权重路径，这一步不会加载模型。
PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
from pathlib import Path
from agent_rag.lab import load_settings

cfg = load_settings(Path("agent-rag")).embedding
print(cfg.model_dir, cfg.batch_size)
assert (cfg.model_dir / "model.safetensors").is_file()
PY
```

[BgeEmbedder.__init__](../src/agent_rag/embeddings.py) 已支持本地加载。应用层按下面的方式注入参数。在已经有 `lab` 或 `runtime` 的地方直接使用 `lab.settings.embedding` 或 `runtime.settings.embedding`，避免每次编码都读配置。

```python
from pathlib import Path
from agent_rag.embeddings import BgeEmbedder
from agent_rag.lab import load_settings

cfg = load_settings(Path("agent-rag")).embedding
embedder = BgeEmbedder(cfg.model_dir, batch_size=cfg.batch_size)
```

`PreTrainedTokenizerBase` 和 `PreTrainedModel` 用来标注属性类型。加载时调用 `AutoTokenizer.from_pretrained` 和 `AutoModel.from_pretrained`，让 Transformers 根据本地配置选择具体实现。分词器和模型保存在实例中，后续 `encode` 复用即可。`space_id` 与 `encode` 仍保留手写入口。

### 写之前先确定输入约定

1. **创建一次模型。** 把分词器和模型初始化放进 `__init__`。同一实例重复编码多个批次，避免每次查询都从磁盘加载权重。
2. **区分查询与文档。** 本实验按 [BGE 模型说明](https://huggingface.co/BAAI/bge-small-zh-v1.5#model-list) 为短查询加中文检索指令，文档直接用准备好的文本。这个前缀属于本次模型配置。更换编码器时要重新查看对应要求。
3. **分批并保持顺序。** 给较短的句子补齐长度，传入 `attention_mask`。`batch_size` 控制一次前向运行的条数，`limit` 控制一条文本能占多少个 Token。
4. **留意两个 512。** 这个模型的最大位置数与向量维度碰巧都是 512。第一项包括特殊标记和查询前缀，第二项是每条向量固定有多少个数。把 240 个字符切成一片，仍要用实际分词器检查长度。
5. **决定超长怎么办。** 本节选择明确报错，让调用者缩短窗口或分段，不让尾部悄悄消失。分词时临时允许到 513 个位置，仅为检测超限。任何长度超过 512 的结果在进入模型之前就被拒绝。
6. **固定向量空间。** `space_id` 记录模型、权重版本、维度、池化、归一化及查询和文档的编码约定。本例假定目录内容与下载命令一致。若改用自己的权重或前缀，应同步修改标识。标题模板和切片方式另存到索引快照清单。

### 编码流程图

```mermaid
flowchart TD
    A["输入 texts 和 is_query"] --> B{"空批次？"}
    B -->|是| Z["返回空元组"]
    B -->|否| C{"含空白条目？"}
    C -->|是| X["ValueError"]
    C -->|否| D["按原顺序取一个批次"]
    D --> E{"查询还是文档？"}
    E -->|查询| F["添加检索指令"]
    E -->|文档| G["使用传入的检索文本"]
    F --> H["分词、补齐、生成 mask"]
    G --> H
    H --> I{"超过模型长度限制？"}
    I -->|是| X
    I -->|否| J["模型前向计算"]
    J --> K["取 CLS，按行做 L2 归一化"]
    K --> L["核对维度和向量长度，按顺序追加"]
    L --> M{"还有批次？"}
    M -->|有| D
    M -->|没有| N["返回 tuple of Vector"]
```

<details>
<summary>手写后再对照 · BgeEmbedder 参考实现</summary>

```python
from pathlib import Path

import torch
from torch.nn import functional as F
from transformers import AutoModel, AutoTokenizer

from .models import Vector


MODEL_ID = "BAAI/bge-small-zh-v1.5"
REVISION = "7999e1d3359715c523056ef9478215996d62a620"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class BgeEmbedder:
    """本地 CPU 版本。一个实例可复用多次，文档和查询共用模型。"""

    def __init__(self, model_dir: Path, *, batch_size: int = 16) -> None:
        if type(batch_size) is not int or batch_size <= 0:
            raise ValueError("batch_size 必须为正整数")
        self.batch_size = batch_size
        # 指向准备步骤下载的固定版本。禁止推理时再联网下载模型。
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
        self.model = AutoModel.from_pretrained(
            model_dir, local_files_only=True, use_safetensors=True
        ).eval()
        self.dimension = self.model.config.hidden_size
        self.limit = min(
            self.tokenizer.model_max_length,
            self.model.config.max_position_embeddings,
        )

    @property
    def space_id(self) -> str:
        # 查询指令和文档规则是一对约定。两端使用相同标识，不能按本次 is_query 分家。
        return f"{MODEL_ID}@{REVISION}:d{self.dimension}:cls:l2:q-zh-v1:doc-no-prefix-v1"

    @torch.inference_mode()
    def encode(self, texts: tuple[str, ...], *, is_query: bool) -> tuple[Vector, ...]:
        """按原顺序批量编码。拒绝空白与超长输入，避免悄悄丢掉证据。"""
        if not texts:
            return ()
        if any(not text.strip() for text in texts):
            raise ValueError("存在空白输入")

        prefix = QUERY_PREFIX if is_query else ""
        vectors: list[Vector] = []
        for start in range(0, len(texts), self.batch_size):
            batch = [prefix + t for t in texts[start:start + self.batch_size]]

            # 多留一个检测位置。超过上限的行会保留到 limit + 1，再整批拒绝。
            # 这样即使遇到超长文本，也不会把整段长文本填充给同批其他行。
            inputs = self.tokenizer(
                batch, padding=True, truncation=True,
                max_length=self.limit + 1, return_tensors="pt",
            )
            if inputs["input_ids"].shape[1] > self.limit:
                raise ValueError(f"从第 {start + 1} 条开始的批次超过 {self.limit} Token")

            # [批大小, 序列长度, 维度] → [批大小, 维度]，取每行第 0 个位置。
            hidden = self.model(**inputs).last_hidden_state
            pooled = hidden[:, 0, :]
            if pooled.shape != (len(batch), self.dimension):
                raise ValueError("向量数量或维度不匹配")

            # dim=1 表示每条文本单独归一化，不能把同一批的不同文本混在一起。
            rows = F.normalize(pooled, p=2, dim=1)
            lengths = rows.norm(dim=1)
            if not torch.allclose(lengths, torch.ones_like(lengths), atol=1e-5):
                raise ValueError("模型未返回有效的单位向量")

            # 转为项目的 Vector 类型，避免检索层依赖 PyTorch 张量。
            vectors.extend(tuple(row) for row in rows.tolist())

        return tuple(vectors)
```

</details>

### 读懂这几个 Python 和 PyTorch 写法

| 写法 | 含义 | 用错会怎样 |
| --- | --- | --- |
| `@property` | `enc.space_id` 作为只读属性访问 | 写成 `enc.space_id()` 就会尝试调用一个字符串 |
| `model.eval()` | 使用评估模式，包括停用训练期的 dropout | 重复编码相同文本可能得到抖动的结果 |
| `@torch.inference_mode()` | 推理时关闭自动求导等开销 | 只调用 `eval()` 仍可能构建梯度计算图 |
| `self.model(**inputs)` | 将 `input_ids`、`attention_mask` 等作为具名参数传给模型 | 漏掉 mask 会让填充影响结果 |
| `F.normalize(..., dim=1)` | 每一行沿 512 个分量计算自己的长度 | 用 `dim=0` 会把同一批的不同句子混在一起 |
| `vectors.extend(...)` | 按序追加每一行 | 用 `append` 一次追加整个批次会多出一层嵌套 |

参考 PyTorch 官方 [模型评估模式](https://docs.pytorch.org/docs/stable/generated/torch.nn.Module.html#torch.nn.Module.eval)、[推理模式](https://docs.pytorch.org/docs/stable/generated/torch.autograd.grad_mode.inference_mode.html) 和 [normalize](https://docs.pytorch.org/docs/stable/generated/torch.nn.functional.normalize.html)。本节把张量转成元组是为了与项目接口一致。大规模检索可以在适配器内部批量做矩阵运算。

## 在调试器里观察编码

### 实验一　北京差旅问题

实现两个方法后运行。这里的五条句子都是为本实验构造的独立候选。最后两条故意互相冲突，用来测试相似度的边界。

```bash
PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
from pathlib import Path
from agent_rag.embeddings import BgeEmbedder, QUERY_PREFIX
from agent_rag.lab import load_settings
from agent_rag.retrieval import cosine

cfg = load_settings(Path("agent-rag")).embedding
enc = BgeEmbedder(cfg.model_dir, batch_size=cfg.batch_size)
question = "去北京出差，酒店可以报销多少钱？"
docs = (
    "每天上午9点上班。",
    "北京住宿标准为500元每天。",
    "工作满一年享受5天年假。",
    "北京住宿允许报销。",
    "北京住宿不允许报销。",
)
print("tokens", enc.tokenizer.tokenize(docs[1]))
print("ids", enc.tokenizer(docs[1])["input_ids"])
print("含前缀的查询长度", len(enc.tokenizer(QUERY_PREFIX + question)["input_ids"]))
q, = enc.encode((question,), is_query=True)
vectors = enc.encode(docs, is_query=False)
print("维度", len(q), "查询前五维", [round(x, 5) for x in q[:5]])
for text, vector in zip(docs, vectors, strict=True):
    print(f"{cosine(q, vector):.4f}", text)
print("肯定与否定条款之间", round(cosine(vectors[-2], vectors[-1]), 4))
PY
```

`q, = ...` 表示把恰好包含一个元素的结果解包给 `q`。模型返回零条或多条时会立即报错。

本机使用 Python 3.12、CPU、上述固定版本得到以下数值。不同设备出现末位浮点差异时，先比较近似值和排序。

```text
含前缀的查询长度 37
维度 512 查询前五维 [-0.04187, 0.05287, -0.01327, 0.0144, 0.00207]
0.2853 每天上午9点上班。
0.5672 北京住宿标准为500元每天。
0.3607 工作满一年享受5天年假。
0.6508 北京住宿允许报销。
0.6013 北京住宿不允许报销。
肯定与否定条款之间 0.9105
```

输出按输入顺序排列。前三句里，住宿标准最相关。加上最后两句后，最高分变成“允许报销”，它仍没有回答“多少钱”。如果只取 Top-1 就会丢掉金额。即使 Top-3 包含金额，也要检查来源、适用条件和冲突。资料冲突且无法确定有效版本时，应提示冲突，不能用余弦投票决定政策。

### 实验二　同一个“行”怎样受上下文影响

下面直接看模型内部，跳过查询指令。两句话里的“行”处在同一位置。这里临时返回各层隐藏状态用于学习，平时只取最后一层即可。

```bash
PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
from pathlib import Path
import torch
from agent_rag.embeddings import BgeEmbedder
from agent_rag.lab import load_settings

cfg = load_settings(Path("agent-rag")).embedding
enc = BgeEmbedder(cfg.model_dir, batch_size=cfg.batch_size)
texts = ["银行可以存钱。", "步行可以锻炼。"]
batch = enc.tokenizer(texts, padding=True, return_tensors="pt")

# 下标 0 是 [CLS]，下标 2 正好都是“行”。先确认分词，再比较。
print([enc.tokenizer.convert_ids_to_tokens(row) for row in batch["input_ids"]])
with torch.inference_mode():
    states = enc.model(**batch, output_hidden_states=True).hidden_states
    for index, layer in enumerate(states):
        u, v = layer[:, 2, :]
        score = torch.cosine_similarity(u, v, dim=0).item()
        print(index, round(score, 4))
PY
```

| 比较的位置 | 输入嵌入层 | 第 1 层 | 第 2 层 | 第 3 层 | 第 4 层 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 两句中下标 2 的“行” | 1.0000 | 0.7867 | 0.8355 | 0.8697 | 0.4865 |

这个实验说明上下文改变了同一词元的表示。各层的数值并不单调，不能用某一层分数断言模型理解了哪一种读音。这里比较的是一个词元，真正做整句检索时使用第 0 个位置的最终表示。

### PyCharm 断点

可以把实验一中 `PY` 之间的 Python 部分保存为本地练习脚本 `agent-rag/data/probe_embedding.py`。解释器选 `.venv/bin/python`，工作目录选仓库根目录，确认 `agent-rag/src` 为源码根目录。

1. 在 `prefix = ...` 停下，观察两次调用的 `is_query` 和 `texts`。
2. 在模型调用前看 `inputs["input_ids"].shape` 和 `inputs["attention_mask"]`。第一个问题长度含指令和特殊标记为 37。五条文档会补齐到这批最长的一条。
3. 在 `pooled = ...` 看 `hidden.shape`。分别检查查询只有一行、五条资料输出五行，以及最后一维为 512。
4. 在 `return tuple(vectors)` 看 `len(vectors)` 和 `len(vectors[0])`。回到调用处检查 `cosine` 的两个输入都是一维。

## 测试和验收

[配置测试](../tests/test_embedding_config.py) 已加入默认回归。[初始化与编码测试](../tests/embedding_lab.py) 沿用手写练习的命名，只有显式指定时才运行。以下命令分别对应四个进度点，逐步消除占位异常。

```bash
# 1. 先验证相对路径、批大小和配置独立性。这一步无需权重。
./agent-rag/infra/test.sh tests.test_embedding_config

# 2. 验证初始化。先模拟加载器，再让本地 BGE 完成一次前向计算。
HF_HUB_OFFLINE=1 ./agent-rag/infra/test.sh \
    tests.embedding_lab.BgeInitTests tests.embedding_lab.BgeTests.test_local_model

# 3. 完成 space_id 后，加载一次本地权重，检查索引标识。
./agent-rag/infra/test.sh tests.embedding_lab.BgeTests.test_space_id

# 4. 完成 encode 后，离线运行整组练习。
HF_HUB_OFFLINE=1 ./agent-rag/infra/test.sh tests.embedding_lab
```

| 调试入口 | 重点观察 |
| --- | --- |
| `BgeInitTests.test_load_local_resources_once` | 模拟模型维度 16、位置上限 64、分词器上限 128。模型要进入 eval 模式，两种资源各加载一次 |
| `BgeInitTests.test_invalid_batch_before_loading` | 零、负数、布尔值和小数都要在加载前拒绝 |
| `BgeTests.test_local_model` | 读取本地权重，验证评估模式、输入上限、输出形状和数值有限性，无需实现 `encode` |
| `BgeTests.test_space_id` | 权重版本、模型名和维度能区分不同向量空间 |
| `BgeTests.test_batch_matches_single` | 三条文本按 2 + 1 分批，返回顺序、维度、方向和单位长度都正确 |
| `BgeTests.test_query_instruction` | 给问题自动添加一次检索指令，文档不重复添加 |
| `BgeTests.test_empty_and_blank`、`test_limits` | 空集合、空白输入、510 个“北”加两个特殊位置，以及查询前缀造成的越界 |
| `BgeTests.test_retrieve_beijing_hotel` | 在三条候选中，住宿标准应比考勤与休假更相关 |

所有方法完成后，最后一条命令应通过 9 项练习。接着用[三组检索实验](labs/embedding-evaluation.md)复核检索效果。PyCharm 中选择仓库根目录的 `.venv/bin/python`，把 `agent-rag/src` 标为 Sources Root，按测试方法旁的 Debug 按钮逐项调试。

| 观察到的故障 | 先查哪里 |
| --- | --- |
| `NotImplementedError: 03A` | 看异常末行对应的空间标识或批量编码练习，逐个完成后移除对应占位异常 |
| `No module named torch` 或 `transformers` | 对照上面的版本检查，核实当前进程的 `sys.executable`，重新运行 `./agent-rag/infra/setup_bge.sh` 并重启测试进程 |
| `No module named agent_rag.embeddings` | 确认运行的是 `agent-rag/src` 源码，检查工作目录和 `PYTHONPATH`，排除构建副本 `build/lib` |
| 句子的向量依赖同批其他句子 | 检查 mask、评估模式、归一化轴和返回顺序 |
| 窗口明明是 240，模型仍然报超长 | 检查实际 Token 数、章节与文档前缀、特殊标记，回到切片策略调整 |
| 维度相同却检索混乱 | 检查模型版本、查询指令、池化规则、文档模板和向量行号是否错位 |
| 回答错但检索分数高 | 逐条核对原文里有没有所需金额、时间、条件与例外。区分漏检、裁剪和推理错误 |

## 本节完成后

- [ ] 能解释词元编号如何变成上下文表示，以及 BGE 为什么取最后一层的 CLS。
- [ ] 能手算余弦，知道零向量和维度不一致时为什么必须报错。
- [ ] 能验证同一批次的输入和输出逐行对应，过长查询不会被静默截断。
- [ ] 能解释为什么分数 0.9105 的两条规定仍然互相矛盾。
- [ ] 用 [本地检索实验](labs/embedding-evaluation.md) 复核 q14、q15、q16、q18，比较带标题与不带标题的收益。

接下来手写 [MemoryIndex.visible 和 DenseRetriever.search](../src/agent_rag/retrieval.py)。先过滤租户和权限组，再在可见候选中取 Top-K。最后把文档批量编码接到 [IndexBuilder.build](../src/agent_rag/ingestion.py)，校验每批的数量、维度、空间与原文对应关系，全部通过后再发布快照。
