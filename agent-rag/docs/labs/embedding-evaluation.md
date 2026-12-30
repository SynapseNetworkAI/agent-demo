# Embedding 实验 · 给切片加标题，检索会更好吗

[返回手写教程](../embedding-cosine.md) · [60 条逐题结果 CSV](embedding-lab-v1.csv) · [原始题集](../../examples/questions.csv) · [实验记录模板](../experiment.md)

本次实验要回答两个问题。章节标题能不能帮用户找到漏掉的原文？加入文档标题后，增加的输入量有没有换来更好的排名？

**本机实测**　只用正文时，q15 需要的两个章节只有一个进入前 3。补上章节标题后两个都找到了。继续加入文档标题，15 道可回答题的汇总指标没有再提升。这个结果适用于当前 5 篇教学资料、10 个切片和这次模型配置。遇到同名章节、不同部门或更长文档时要重测。

## 1. 三组实验只改变文档的表达方式

从 [SectionWindow](../../src/agent_rag/ingestion.py) 得到 `Chunk`，保留文档编号、版本、章节、原文和偏移。把 `chunk` 临时渲染为供向量化的字符串，然后保存原片号与向量的对应关系。传给回答器时仍按原文区间核实。

以 [lease.md](../../examples/corpus/lease.md) 的第二节为例。下表省略了正文后半部分，实验脚本会使用完整正文。

| 组别 | 供 Embedding 使用的文本示意 | 要验证的假设 |
| --- | --- | --- |
| A · 正文 | `租约到期只说明旧票据失效，外部工具可能已经执行。…` | 仅凭具体句子能够定位多少资料 |
| B · 章节与正文 | `重放风险\n租约到期只说明旧票据失效，外部工具可能已经执行。…` | “重放风险”能否提供正文缺少的概括 |
| C · 文档、章节与正文 | `租约与接管 > 重放风险\n租约到期只说明旧票据失效，外部工具可能已经执行。…` | 加入上级标题能否进一步消除歧义 |

**先验证实验前提。** 当前 `SectionWindow` 在每节首片中保留标题行。直接将 `chunk.text` 当作 A，实际已经用上了标题。脚本先核对首行再从检索副本移除标题，保证只添加一次。本实验特意限制为一节一片。长文档中后续片可能从正文中间开始，不能机械删除第一行，应该按解析时记录的标题范围处理。

```mermaid
flowchart TD
    S["相同的 10 个片段，原文不变"] --> A["A 正文"]
    S --> B["B 章节 + 正文"]
    S --> C["C 文档标题 + 章节 + 正文"]
    A --> D["分别构建三组文档向量"]
    B --> D
    C --> D
    Q["相同问题只编码一次"] --> F["使用相同的查询向量"]
    D --> V["先限制租户和访问组"]
    F --> R["对授权候选计算余弦并取前 3"]
    V --> R
    R --> M["按题号输出命中来源、分数与排名"]
    G["离线标准章节与可答标签"] --> M
    M --> H["比较三组的改进、回退和输入量"]
```

### 实验条件

- 复现环境为工作区根目录 `.venv`、Python 3.12、PyTorch 2.8.0 和 Transformers 5.15.1。使用[教程参考实现](../embedding-cosine.md#实现本地编码器)重新运行三组实验，60 条结果与[参考 CSV](embedding-lab-v1.csv)一致。比较分数时保留四位小数。
- 语料来自 [sources.csv](../../examples/sources.csv)，快照 `lab-v1`，配置来自 [application.toml](../../config/application.toml)。窗口 240、重叠 40，每份资料有两节。
- 用 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5/tree/7999e1d3359715c523056ef9478215996d62a620) 在 CPU 上运行。模型文件和依赖与 [环境准备](../embedding-cosine.md#实现本地编码器) 一致。CLS 池化，按行 L2 归一化，只给查询加中文检索指令。
- 所有题共用同一轮查询向量。按租户和用户组先过滤，余弦降序，同分按片号升序。每组都用 K=3。无 BM25、重排、Agent、生成模型和自动裁判。
- 用 15 道有标准证据的题计算检索指标。其余 5 道题保留有效候选和分数，单独检查权限和无答案风险。问题、标准答案、标准章节都没有拼入文档向量。
- 表中 Token 仅计编码一次文档时的有效输入，包括特殊标记，排除填充、查询和生成。它反映文本输入量。三组向量行数和维度相同，向量本身占用的字节数也相同。
- 编码器的 `space_id` 相同，A、B、C 的输入模板不同。实验单独建表，实际发布时还应将模板版本写入快照清单，变更模板后重建对应的文档向量。

## 2. 先读结果，再手算一题

| 组别 | 文档 Token | 首位命中 | 平均 Recall@3 | MRR@3 | 全证据进入前 3 |
| --- | ---: | ---: | ---: | ---: | ---: |
| A 正文 | 587 | 14/15 | 0.9667 | 0.9667 | 14/15 |
| B 加章节 | 622 | 15/15 | 1.0000 | 1.0000 | 15/15 |
| C 再加文档标题 | 682 | 15/15 | 1.0000 | 1.0000 | 15/15 |

查看 [逐题 CSV](embedding-lab-v1.csv)。每一行对应一个组别和一道题。`ref1` 到 `ref3` 是授权后排名前三的来源，`score1` 到 `score3` 是对应余弦。两列评测指标为空表示没有标准章节可用于检索计分。表中分数四舍五入到四位小数，排序使用未舍入的值。

- **首位命中**　第一条属于标准章节就算命中。多证据题仍可能缺少另一个章节。
- **Recall@3**　前 3 片覆盖的不同标准章节数除以该题所需的标准章节总数，再对可答题取平均。重复命中同一章只算一次。
- **MRR@3**　首条正确片在第 i 位记为 1/i，前 3 无命中记 0，再按题平均。
- **全证据命中**　所有必要章节都在前 3 的题数。正式长文档还需验证必要句子有没有出现在命中的片中。

### q15 · 首条命中仍可能漏掉关键证据

题目问“如何避免重复执行工具和重复记录同一次调用？”需要 [lease 的重放风险](../../examples/corpus/lease.md) 和 [sessions 的执行编号](../../examples/corpus/sessions.txt) 两处资料。

| 排名 | A 正文 | B 加章节 | C 再加文档标题 |
| --- | --- | --- | --- |
| 1 | 执行编号 0.6134 | 执行编号 0.6202 | 执行编号 0.6141 |
| 2 | 用量 0.5828 | 用量 0.5747 | 用量 0.5618 |
| 3 | 候选与领取 0.5083 | **重放风险 0.5253** | **重放风险 0.5187** |

三组首个正确结果都排第一，所以该题 RR@3 都是 1。A 只命中一个必要章节，Recall@3 为 1/2，B 与 C 为 2/2。给 A 的回答器只看前 3 片，它可能知道同一结果要沿用调用编号，却缺少“结果未知时先核对凭据”的依据。

### q14 与 q16 · 同一句问题，两种权限

两题都问“演练标记是什么？”。q14 具有 ops 权限，A 把目标章节排到第 2，B 将它提升为第 1。q16 只有 public 权限，三个版本都不允许它拿到任何 ops 片段。两题的文本可以相同，缓存检索结果时仍须区分访问范围和索引版本。

这也解释了 A 中两个均值为何碰巧一致。q14 的 RR@3 少了 0.5，q15 的 Recall@3 少了 0.5。两项均值都是 `14.5 / 15`，对应不同问题。只看汇总很容易漏掉差别。

### q18 与 q19 · 用反例检查阈值

B 组 q18 问“Worker 默认续租间隔多少毫秒？”，最高分 0.5260，对应的条款只写了何时到期。q19 要求给出价格下调百分比，最高分 0.6074，但资料没有下降比例。与此同时，q15 的关键条款只有 0.5253。

假如一律丢弃低于 0.55 的结果，就会丢掉 q15 的必要条款，却仍留下 q19 的无答案候选。应把“检索是否相关”和“证据能否支持具体结论”分开验收。真正的拒答率要等回答器接入后再测。

## 3. 自己复现实验

完成 [编码器和余弦教程](../embedding-cosine.md) 后在仓库根目录运行。已有的 `DenseRetriever.search`、`retrieval_score` 还可以留作后续练习。本实验直接用小规模穷举做对照，能检查你以后实现的排序器和评测器。

<details>
<summary>展开完整脚本 · 运行后生成自己的 60 条结果</summary>

```bash
# 按教程完成 setup_bge.sh 后，在仓库根目录使用同一解释器离线复现。
HF_HUB_OFFLINE=1 PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
import csv
from pathlib import Path
from statistics import mean

from agent_rag.embeddings import BgeEmbedder
from agent_rag.ingestion import DocumentLoader, FixedWindow, SectionWindow
from agent_rag.lab import load_lab
from agent_rag.models import Chunk
from agent_rag.retrieval import cosine


def render(chunk: Chunk, mode: str) -> str:
    """本次实验只处理 lab-v1 的短章节，每节正好一片。"""
    # 切分器在原文中保留了标题。先验证首行，再去掉，避免重复加标题。
    first, sep, rest = chunk.text.partition("\n")
    if not sep or not chunk.section or first.strip() not in (
        chunk.section, "## " + chunk.section
    ):
        raise ValueError("本实验要求每片从章节标题开始，请检查切法")
    body = rest.strip()
    if mode == "A":
        return body
    if mode == "B":
        return f"{chunk.section}\n{body}"
    if mode == "C":
        return f"{chunk.source.title} > {chunk.section}\n{body}"
    raise ValueError(mode)


root = Path("agent-rag")
lab = load_lab(root)
cfg = lab.settings
splitter = SectionWindow(FixedWindow(cfg.size, cfg.overlap))
chunks = tuple(
    c for source in lab.sources
    for c in splitter.split(DocumentLoader().load(source))
)
# 本实验只在一章一片时成立。长文档要改用按原文区间评测。
assert len(chunks) == len({(c.source.doc_id, c.section) for c in chunks}) == 10

enc = BgeEmbedder(cfg.embedding.model_dir, batch_size=cfg.embedding.batch_size)
cases = lab.examples
queries = enc.encode(tuple(q.question for q in cases), is_query=True)

records = []
for mode in ("A", "B", "C"):
    texts = tuple(render(c, mode) for c in chunks)
    vectors = enc.encode(texts, is_query=False)
    rows = tuple(zip(chunks, vectors, strict=True))
    token_count = sum(len(ids) for ids in enc.tokenizer(list(texts))["input_ids"])
    scores = []
    for case, query in zip(cases, queries, strict=True):
        # 先按租户和可见组过滤。只对可见文档计算余弦，按片号打破同分。
        ranked = [
            (cosine(query, vector), chunk)
            for chunk, vector in rows
            if chunk.source.tenant == case.scope.tenant
            and chunk.source.group in case.scope.groups
        ]
        ranked.sort(key=lambda pair: (-pair[0], pair[1].chunk_id))
        top = ranked[:3]
        refs = [f"{c.source.doc_id}#{c.section}" for _, c in top]
        if case.case_id == "q16":
            assert all(c.source.group != "ops" for _, c in top)
        # 原文和问题不写入结果表，只存本地教学集的题号、来源和分数。
        row = [mode, case.case_id, "yes" if case.answerable else "no"]
        for ref, (s, _) in zip(refs, top, strict=True):
            row.extend((ref, f"{s:.4f}"))

        # 金标准只在排名确定之后用于判分。无答案题没有 Recall 分母。
        if not case.answerable:
            records.append(row + ["", ""])
            continue
        gold = case.evidence
        recall = len(gold.intersection(refs)) / len(gold)
        rr = next((1 / i for i, r in enumerate(refs, 1) if r in gold), 0.0)
        records.append(row + [f"{recall:.4f}", f"{rr:.4f}"])
        scores.append((int(refs[0] in gold), recall, rr, int(recall == 1)))

    hit, rec, rr, full = zip(*scores)
    print(mode, "统计", len(texts), token_count, len(scores),
          sum(hit), round(mean(rec), 4), round(mean(rr), 4), sum(full))

# 写入已忽略的实验目录，不覆盖 docs 下的参考成绩。
out = root / "data/experiments/embedding-lab-v1.csv"
out.parent.mkdir(parents=True, exist_ok=True)
with out.open("w", encoding="utf-8", newline="") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(["mode", "case_id", "answerable", "ref1", "score1", "ref2",
                     "score2", "ref3", "score3", "recall_at_3", "rr_at_3"])
    writer.writerows(records)
PY
```

</details>

预期输出的列依次为组别、统计标识、文档片数、输入 Token、可答题数、首位命中数、平均 Recall@3、MRR@3、全证据命中数。

```text
A 统计 10 587 15 14 0.9667 0.9667 14
B 统计 10 622 15 15 1.0 1.0 15
C 统计 10 682 15 15 1.0 1.0 15
```

结果写入 `agent-rag/data/experiments/embedding-lab-v1.csv`。若结果不同，先检查样本版本、标题是否被重复拼接、分词器和查询前缀、模型权重、池化及权限过滤。正常的浮点末位差异不必强行对齐。重点检查候选顺序和丢失的证明材料。

## 4. 下一轮怎样验证泛化

1. 在原题之外加未用于选参数的改写题，例如把 q13 改为“真正再跑一次还沿用上回的编号吗”。同一题的不同问法按组分配到开发集或保留集，防止泄漏。
2. 增加两篇同名“价格”章节但产品不同的资料，看 C 能否消除歧义。将一篇扩展到多窗口，单独查看后续片是否缺少标题语境。使用 [原文区间评测](../fixed-window.md#接入检索后的验证) 检查关键句。
3. 固定 B，只切换是否给查询加检索指令。再另做一轮比较词法、向量和混合检索。每轮只改一个因素，保留模型和索引版本，逐题比较。
4. 接入问答后，在相同的输入预算下单独检查答案正确性、引用支持、越权、拒答、延迟和费用。把退步题写入 [实验记录](../experiment.md)。

当前样本可先保留 B 作为下一轮对照基线。B 相对 A 多用 35 个文档 Token，修复了 q14 的首位排名和 q15 的证据缺口。C 再增加 60 个 Token，现有指标没有新增益。这里的 15/15 只证明这套教学资料的检索表现，不能作为生产系统的问答准确率。
