# 练习 02 · 手写 FixedWindow.split 固定窗口切分

[上一节 · DocumentLoader](document-loader.md) · [入库架构](architecture.md#1-资料入库) · [逐单元评测](evaluation-guide.md) · [八周学习计划](learning-plan.md)

打开 [lease.md](../examples/corpus/lease.md)，看最后一句“结果未知时需要核对，禁止盲目重复发送。”假如检索只返回了“结果未知时需要核对”，回答器就可能漏掉禁止重复发送的限制。**切分时要尽量让一条规则的条件和结论留在一起，同时保留回查原文的位置。**

这一节只修改 [ingestion.py](../src/agent_rag/ingestion.py) 里的 `FixedWindow.split`。你会先手算窗口，再实现循环，最后用真实文档比较不同参数。第一次阅读可以先跳过折叠的[完整参考实现](#完整参考实现)。

| 想解决的问题 | 从哪里读 |
| --- | --- |
| 从哪段代码开始，为什么最后一片要停 | [先手算再写循环](#先手算再写循环) |
| 为什么要重叠，越多越好吗 | [用租约条款看重叠](#用租约条款看重叠) |
| 怎样知道自己写对了 | [验证代码正确性](#验证代码正确性) |
| 怎样决定大小和重叠长度 | [选择参数](#选择参数) |
| 切片是否有利于回答问题 | [离线评测实验](#离线评测实验) · [接入检索后的验证](#接入检索后的验证) |

## 从文档到切片

```mermaid
flowchart LR
    S["Source 文件与元数据"] --> L["DocumentLoader.load"]
    L --> D["Document 清洗后的全文"]
    D --> F["FixedWindow.split"]
    F --> C["按起点排序的 Chunk 元组"]
    C --> E["Embedder.encode"]
    E --> I["发布索引"]
    C -.-> V["检查来源、区间、覆盖与开销"]
    V -.->|调整一项参数再跑| F
    style F fill:#185c9d,color:#fff
```

这是**入库阶段**。以后用户提问时，检索器从已建好的索引里取相关片段。Agent 可以用新的查询再搜一次。切片窗口管一篇文档如何拆分，Agent 的上下文窗口管一次模型请求能放多少内容，两个预算分别计算。

上节的 `DocumentLoader` 已完成解码和换行清洗。打开 [models.py](../src/agent_rag/models.py)，对照下表理解本次输入和输出。

| 对象或字段 | 含义 |
| --- | --- |
| `doc.source` | 原文的编号、版本、租户和访问组。每片都要保留 |
| `doc.text` | 已清洗全文，是下标的唯一基准 |
| `FixedWindow(size=5, overlap=2)` | 每片最多 5 个字符，相邻两片共用 2 个字符 |
| `Chunk.start`、`Chunk.end` | 从 0 开始的左闭右开区间，包含起点，不包含终点 |
| `Chunk.text` | 必须等于 `doc.text[start:end]`，不要额外去空格、插标题或删换行 |
| `Chunk.chunk_id` | 同一个输入在相同配置下重复运行，编号要一致。不同片要能区分 |
| `Chunk.section`、`Chunk.page` | 纯固定窗口还没有识别标题，本节用空字符串表示章节未知。样本没有页码，沿用 `None` |

`split(self, doc: Document) -> tuple[Chunk, ...]` 表示接收一篇文档，返回零个或多个有序的 `Chunk`。这里的 `...` 在类型提示里表示元组长度不固定。循环中用列表追加，最后一次性转成元组。

## 先手算再写循环

### 读测试，预测结果

在仓库根目录 `agent-demo` 执行。本节只需要 [LoaderTests 和 ChunkTests](../tests/ingestion_lab.py) 的一部分，不需要模型密钥。

```bash
./agent-rag/infra/test.sh tests.ingestion_lab.LoaderTests
./agent-rag/infra/test.sh tests.ingestion_lab.ChunkTests.test_offsets
./agent-rag/infra/test.sh tests.ingestion_lab.ChunkTests.test_reject_stalled_window
```

加载器测试应通过。后两项如果报告 `NotImplementedError: 02 固定窗口`，说明已经进入正确方法。`test_section_uses_document_offsets` 属于后面的 `SectionWindow`，单独验收。

先在纸上写下 `0123456789`。本例 `size = 5`，`overlap = 2`。上一片的最后两个字符要出现在下一片开头，所以起点只前进 `5 - 2 = 3`。

```text
字符位置    0 1 2 3 4 5 6 7 8 9
第 1 片    0 1 2 3 4             [0, 5)
第 2 片          3 4 5 6 7       [3, 8)
第 3 片                6 7 8 9   [6, 10)
```

| 轮次 | start | end = min(start + size, n) | text[start:end] | 下一步 |
| --- | --- | --- | --- | --- |
| 1 | 0 | 5 | `01234` | 起点加 3 |
| 2 | 3 | 8 | `34567` | 起点加 3 |
| 3 | 6 | 10 | `6789` | 已覆盖最后一个字符，立即结束 |

`text[3:8]` 取到下标 3、4、5、6、7，长度恰好是 `8 - 3 = 5`。第 3 片算出的自然终点是 11，要截到 10。Python 切片本身能容忍越界，但存入 `Chunk.end` 的数值也必须正确。参见 [Python 官方教程的字符串切片](https://docs.python.org/zh-cn/3.12/tutorial/introduction.html#text)。

**最容易写错的地方**　只用 `while start < n` 或直接遍历 `range(0, n, step)`，本例还会走到 `start = 9`，又生成一片 `"9"`。它完全包含在第 3 片里。正确顺序是先保存本片，再判断 `end == n`，满足就停止。

### 执行流程图

```mermaid
flowchart TD
    A["输入 doc、size、overlap"] --> B{"0 ≤ overlap < size ？"}
    B -->|否| X["抛出 ValueError"]
    B -->|是| C["step = size - overlap，start = 0，列表为空"]
    C --> D{"start 小于全文长度？"}
    D -->|否，空文本| Z["返回 tuple(chunks)"]
    D -->|是| E["end = min(start + size, n)"]
    E --> F["按原文区间创建 Chunk 并追加"]
    F --> G{"end 已到文末？"}
    G -->|是| Z
    G -->|否| H["start 加上 step"]
    H --> D
```

## 用租约条款看重叠

翻到 [lease.md](../examples/corpus/lease.md) 的最后一行。按当前样本计算，全文 161 个字符，最后一句位于 `[141,160)`，末尾另有一个换行。暂时把窗口设为 50，观察下标 150 附近。

**实验 A，重叠 0。** 步长 50，最后两片从 100 和 150 开始。下图省略较早的正文。

```text
[100,150)   ……已完成且可核实的结果可以复用。结果未知时需要核对
[150,161)   ，禁止盲目重复发送。\n
```

只取第一片，看不到禁止操作。只取第二片，又失去适用条件。字符全部保留了，却没有单片能独立解释这句话。

**实验 B，重叠 10。** 步长变为 40，起点依次为 0、40、80、120。最后一片覆盖 `[120,161)`，包含整句。

```text
[120,161)   ……已完成且可核实的结果可以复用。结果未知时需要核对，禁止盲目重复发送。\n
```

多出的重叠为这次边界提供了上下文。它也会重复编码部分原文，可能让几片近似内容同时占用 Top-K。这个样例改善了句子的完整性，能否搜到正确片段还要另测。

### 重叠能保证多长的证据完整

把必要证据看作一段连续的 L 个字符。长度超过 `size` 时，单片无论怎样移动都放不下。长度不超过窗口时，能否放下还与起点有关。

对于本节这种从 0 开始、严格等步长的字符窗口，有一个可手算的充分条件。若 `overlap ≥ L - 1`，任意连续 L 个字符都能完整落入某一片。最不利的位置是证据从下一个窗口起点的前一个字符开始。此时前一片还能容纳这个字符和后面 `overlap` 个字符。文末截短不影响已经位于原文内的证据。

例如 `size=5, overlap=2` 可以保证任意连续 3 个字符完整出现一次。长度 4 的 `2345` 在本例里会跨片。租约例句有 19 个字符，重叠 10 恰好有效，换个起点就可能失效。这个推导只适用于连续区间，跨文档问题需要组合证据。

## 分步实现

### 第一步　让窗口一定能前进

```python
if not 0 <= self.overlap < self.size:
    raise ValueError("要求 0 <= overlap < size")

step = self.size - self.overlap
```

`size` 必须大于 0。`overlap` 为负会跳过字符，等于 `size` 时步长为 0，大于 `size` 则会往回走。即使 [配置加载](../src/agent_rag/lab.py) 已经校验，测试或其他调用方仍可直接构造 `FixedWindow(5, 5)`，所以方法入口也要检查。这里按项目约定两项均为整数。

### 第二步　准备游标和容器

```python
text = doc.text
n = len(text)
start = 0
chunks: list[Chunk] = []
```

使用局部变量保存本次切分进度。一个 `FixedWindow` 实例可以依次处理多篇文档，每篇都从 0 开始。正常入口会在加载时拒绝空文档。若直接传入空字符串，本节约定返回空元组，避免创建空片。

### 第三步　每一轮只做一片

在 `while start < n` 循环里计算 `end = min(start + self.size, n)`。按 `text[start:end]` 创建切片，用 `chunks.append(chunk)` 放进列表。切片在列表中的顺序就是原文顺序。

编号需要支持重复建库。这里给固定窗口取一个算法版本 `fixed-v1`，再拼接清单中的文档号、文档版本、窗口大小、重叠、起点和终点。比如 `worker:v1:fixed-v1:5:2:3:8`。随机 UUID 会让相同切片下次获得新编号。当前清单的文档号全局唯一，编号与版本均不包含分隔符。若未来引入多租户同名文档或任意分隔符，需要扩展编号规则。

### 第四步　先判断文末，再移动

```python
# 这段放在循环内，排在 chunks.append(chunk) 之后。
if end == n:
    break
start += step
```

`break` 只结束最近一层循环。把 `return tuple(chunks)` 放在循环**外面**，避免第一片保存完就直接返回。也不要写成 `start = end`，否则会丢掉配置的重叠。

## 完整参考实现

<details>
<summary>先手写，再展开核对完整代码与中文注释</summary>

[ingestion.py](../src/agent_rag/ingestion.py) 已导入所需类型，文件中也已有 `FixedWindow` 类。只补齐它的 `split` 方法，保留其他类和练习。

```python
@dataclass(frozen=True)
class FixedWindow:
    size: int
    overlap: int

    def split(self, doc: Document) -> tuple[Chunk, ...]:
        """按固定字符数切分，保留来源与清洗后全文的左闭右开区间。"""
        # 1. 先检查参数。步长必须为正，相邻窗口之间不能漏字。
        if not 0 <= self.overlap < self.size:
            raise ValueError("要求 0 <= overlap < size")

        # 2. 每次向前移动的距离。size=5，overlap=2 时只前进 3。
        step = self.size - self.overlap
        text = doc.text
        n = len(text)
        start = 0
        chunks: list[Chunk] = []

        while start < n:
            # 3. 最后一片允许短于 size，但记录的终点不得超过全文长度。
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
```

</details>

注意，`section=""` 是本练习对“尚未识别章节”的约定。不要用第一行给所有片强行标章。引用时可以先定位到文档版本和字符范围。后面的 `SectionWindow` 会先确定章节，再对超长小节调用固定窗口。

## 验证代码正确性

### 跑已有测试

回到仓库根目录，只运行本节对应的两项。

```bash
./agent-rag/infra/test.sh \
  tests.ingestion_lab.ChunkTests.test_offsets \
  tests.ingestion_lab.ChunkTests.test_reject_stalled_window
```

通过时会看到 `Ran 2 tests` 和 `OK`。第一条检查区间、正文、编号唯一性和重复运行的一致性。第二条检查步长为零时是否及时抛错。默认 `./agent-rag/infra/test.sh` 只发现 `test_*.py`，本节的 `ingestion_lab.py` 需要显式指定。

在 PyCharm 中选择仓库的 `.venv/bin/python`，工作目录设为 `agent-rag`。对 `tests.ingestion_lab.ChunkTests.test_offsets` 执行 Debug，在 `chunks.append(chunk)` 和 `if end == n` 两行设断点，观察 `start`、`end`、`step` 与 `len(chunks)`。第三次经过文末判断时应该已经有三片。

### 自己补几种边界

| 输入 | size / overlap | 期望 | 要排查的错误 |
| --- | --- | --- | --- |
| 空文本，直接构造 Document | 5 / 2 | `()` | 创建了空片 |
| `abc` | 5 / 2 | `[0,3)` | 记录的终点越界 |
| `abcde` | 5 / 2 | `[0,5)` | 刚好一整片又继续切 |
| `abcdefgh` | 5 / 2 | `[0,5) [3,8)` | 满窗口恰好到文末，多切一次 |
| `abcdef` | 3 / 0 | `[0,3) [3,6)` | 无重叠时漏字或重复 |
| `abcdef` | 5 / 4 | `[0,5) [1,6)` | 步长为 1 时提前终止 |
| `甲乙\n丙丁` | 3 / 1 | `"甲乙\n"`、`"\n丙丁"` | 清除了边界换行 |
| 任意正文 | 0 / 0、5 / −1、5 / 5、5 / 6 | `ValueError` | 参数校验缺失 |

下面是可放入 `ChunkTests` 的补充测试方法。文件已有 `SOURCE`、`Document` 和 `FixedWindow`，照现有测试类缩进。先确认非法参数会报错，再测试大量窗口，防止错误步长导致死循环。

```python
def test_fixed_window_restores_text(self):
    """含缩进、空行和中文的正文，切分后去掉重复区仍能还原。"""
    doc = Document(SOURCE, "  甲乙\n\n丙丁戊己\n")
    window = FixedWindow(size=5, overlap=2)
    chunks = window.split(doc)

    self.assertIsInstance(chunks, tuple)
    self.assertEqual(chunks[0].start, 0)
    self.assertEqual(chunks[-1].end, len(doc.text))

    restored = []
    previous_end = 0
    for i, chunk in enumerate(chunks):
        self.assertEqual(chunk.source, doc.source)
        self.assertTrue(0 <= chunk.start < chunk.end <= len(doc.text))
        self.assertLessEqual(len(chunk.text), window.size)
        self.assertEqual(chunk.text, doc.text[chunk.start:chunk.end])

        # 第一片没有重复区，其余各片与上一片重叠指定长度。
        repeated = previous_end - chunk.start
        self.assertEqual(repeated, 0 if i == 0 else window.overlap)
        self.assertGreater(chunk.end, previous_end)

        # 只追加新覆盖的部分，避免把重复区也拼回去。
        restored.append(chunk.text[repeated:])
        previous_end = chunk.end

    self.assertEqual("".join(restored), doc.text)
```

**只测能还原全文还不够。** 如果每次都把全文当成一个片段，照样能还原。所以还要检查长度限制、实际重叠、最后一片、稳定编号，以及下面的证据完整性。

## 选择参数

### 先分清三个数

| 参数 | 约束什么 | 设置不合适的现象 |
| --- | --- | --- |
| `size` | 单个片段最多包含多少字符 | 太小会拆开规则，太大可能混入其他主题并挤占回答预算 |
| `overlap` | 相邻片重复多少字符 | 太小容易断句，太大可能反复命中相同内容 |
| `top_k` | 每次检索保留多少候选片 | 太小会漏掉其他必要来源，太大增加重排和上下文负担 |

[application.toml](../config/application.toml) 的初始配置是 `size=240`、`overlap=40`、`top_k=3`。实际步长为 200。这两个切分参数的单位是 Python 字符串的 Unicode 码点。汉字、换行、空格都会占位置。一个字符对应多少 Token 取决于具体分词器。

**先看样本能不能触发切分。** 当前 [lab-v1 清单](../examples/sources.csv) 里的五份正文长度分别为 191、161、162、153、116。最长的文档也小于 240。直接对整篇使用默认固定窗口，每篇只有一片，改重叠看不到效果。上面的租约实验才特意选了 50。做实验可以直接构造 `FixedWindow(50, 10)`，不用改全局配置。

### 估算重复开销

设一篇非空文档长度为 `n`，窗口大小为 `w`，重叠为 `o`。步长 `d = w - o`。第一片最多覆盖 `w` 个字符，后续每片最多新增 `d` 个字符。

```text
空文档的片数为 0
非空文档的片数 m = 1 + ceil(max(0, n - w) / d)
累计切片字符数   = n + (m - 1) × o
额外字符比例     = (累计切片字符数 - n) / n
```

`ceil` 表示向上取整。用 10 个字符、窗口 5、重叠 2 手算，片数为 `1 + ceil(5 / 3) = 3`，累计字符为 `5 + 5 + 4 = 14`，额外字符比例为 `4 / 10 = 40%`。这个比例的分母是原文长度，极大重叠时它可以超过 100%。

对于很长的文档，`240 / 40` 的相邻重叠占窗口约 16.7%，累计额外字符比例则接近 `40 / 200 = 20%`。短文档只有一片时开销为零。真实嵌入费用要按实际编码的 Token 和价格计算，不能直接把这个百分比当成费用增幅。

### 用自己的题目选择窗口

1. **先定义证据。** 挑一批真实问题，标出正确回答必须看到的最短原文。分别取短事实、完整条款、表格行与表头、适用条件与例外。记录证据长度分布，尤其是中位数和较长的那一组。跨文档问题按来源分别标注。
2. **先固定重叠为零，选择大小。** 在本项目的短样本上可先试 60、120、160、240。长文档应按证据长度另选小、中、大三档。用实际嵌入模型的分词器复核每片连同标题和前缀能否放入模型。回答端还要预留问题、指令、引用与输出空间。
3. **再固定大小，调整重叠。** 先试 0、窗口的 10%、20%，记录每道原来断开的证据有没有变完整。这些只是对照起点。若一条规则长过整个窗口，优先调大窗口、按章节切，或读相邻原文。
4. **最后比较收益与代价。** 固定权限、模型、题集、K 和可用证据预算，分别记录输入覆盖、答题通过率、重复字符、Token 与延迟。质量接近时优先保留开销小的配置。在没参与选参的新问题上复核，再决定是否改默认值。

## 离线评测实验

### 在同一份表格上比较参数

使用 [设备借用规则](labs/boundary-policy.md)，共 202 个字符。正文中有表头、设备行和培训讲师的例外条款。问题为“正式成员中的培训讲师借投影仪 6 天需要付多少超期费？”正确计算为 `(6 − 3 − 2) × 12 = 12` 元。若只读到普通规则，就可能算成 36 元。

本次只判断**一条指定的连续证据是否完整落在至少一个切片里**。先冻结下面四个检查项。每项算一票，与问答题库中的 20 题分开记录。

| 代号 | 必须保持完整的范围 | 当前样本区间 |
| --- | --- | --- |
| A | 标准期限标题和计日规则 | `[20,57)` |
| B | 表头到投影仪一行 | `[59,138)` |
| C | 表头、投影仪行以及整条例外规定 | `[59,174)` |
| D | 归还标题和登记要求 | `[176,201)` |

对一个区间 `[a,b)`，只要存在一片满足 `chunk.start <= a` 且 `b <= chunk.end` 就算本项通过。**单片证据完整率 = 通过项数 / 检查项总数**。检查项有部分重合，目的是诊断边界。这里不评模型答对率，也不把相关片一定会被搜到作为前提。

### 运行离线对照

写完 `FixedWindow.split` 后，从仓库根目录执行。下面沿用本项目 macOS / Linux 终端和根目录虚拟环境。脚本只读样本，手工构造这份独立资料的元数据，不会改写正式清单、配置或索引。

```bash
PYTHONPATH=agent-rag/src:agent-harness/src .venv/bin/python -B - <<'PY'
from pathlib import Path

from agent_rag.ingestion import DocumentLoader, FixedWindow
from agent_rag.models import Source

source = Source(
    doc_id="boundary-policy", version="v1",
    path=Path("agent-rag/docs/labs/boundary-policy.md"),
    title="培训设备借用规则", tenant="lab", group="public",
    updated_at="2026-12-30",
)
doc = DocumentLoader().load(source)
text = doc.text

# 用原文锚点定位边界，样本改动后不依赖写死的数字下标。
def span(first, last):
    a = text.index(first)
    b = text.index(last, a) + len(last)
    return a, b

gold = {
    "A": span("## 标准期限", "借用天数。"),
    "B": span("| 设备类型", "| 投影仪 | 3 | 12 |"),
    "C": span("| 设备类型", "超期单价不变。"),
    "D": span("## 归还", "登记归还时间。"),
}

print("原文长度", len(text), "证据区间", gold)
for size, overlap in [(80, 0), (120, 0), (120, 20), (120, 65),
                      (120, 80), (160, 0), (240, 40)]:
    chunks = FixedWindow(size, overlap).split(doc)
    assert all(c.text == text[c.start:c.end] for c in chunks)
    # 同一条证据被多个片覆盖，也只能算一次通过。
    passed = [
        label for label, (a, b) in gold.items()
        if any(c.start <= a and b <= c.end for c in chunks)
    ]
    total = sum(len(c.text) for c in chunks)
    extra = (total - len(text)) / len(text)
    print(f"{size}/{overlap}  {len(chunks)}片  {total}字符  "
          f"额外{extra:.1%}  完整{len(passed)}/{len(gold)}  {''.join(passed)}")
PY
```

### 对照输出并解释差异

用上面的参考实现在当前样本上得到以下结果。

| size / overlap | 片数 | 累计字符 | 额外字符比例 | 完整项 | 单片证据完整率 |
| --- | ---: | ---: | ---: | --- | ---: |
| 80 / 0 | 3 | 202 | 0.0% | AD | 2/4 |
| 120 / 0 | 2 | 202 | 0.0% | AD | 2/4 |
| 120 / 20 | 2 | 222 | 9.9% | AD | 2/4 |
| 120 / 65 | 3 | 332 | 64.4% | ABCD | 4/4 |
| 120 / 80 | 4 | 442 | 118.8% | ABD | 3/4 |
| 160 / 0 | 2 | 202 | 0.0% | ABD | 3/4 |
| 240 / 40 | 1 | 202 | 0.0% | ABCD | 4/4 |

观察 C 的 `[59,174)`，长度 115。窗口 120 已经足够长，但落点决定它能否放在同一片里。

```text
需要的原文                    [59,174)
120 / 65 的第二片          [55,175)       表头和完整例外都在
120 / 80 的第二片       [40,160)          例外条款没结束
120 / 80 的第三片                 [80,200) 表头开头丢失
```

**重叠从 65 增加到 80，开销更高，C 反而没有通过。** 因为步长从 55 变成 40，所有后续起点随之改变。这里特意选这两组数演示边界变化，不能据此推荐所有文档都重叠 65 个字符。

`240 / 40` 把全文放在了一片里，自然能通过全部结构检查。它在长文档里可能带入大量无关主题。再用长文档、不同起始位置和真实查询复测，才能回答“哪组参数更好”。如果表格经常要求高重叠，试试先按表格结构划分，或命中某行后再补读表头与适用条件。

## 接入检索后的验证

切分器、检索器和回答器分三层评测。第一层现在就能做，后两层等对应练习完成再跑。保留各层结果，避免把一次答错全归因于切片。

```mermaid
flowchart TD
    A["冻结题集、权限和必要原文区间"] --> B["按每组 size 和 overlap 重新切分"]
    B --> C{"区间、覆盖、编号都正确？"}
    C -->|否| D["修复切分代码后重测"]
    C -->|是| E["记录单片证据完整率与额外字符比例"]
    E --> F["用同一编码器分别建索引，取授权 Top-K"]
    F --> G{"必要证据是否进入回答请求？"}
    G -->|否| H["检查候选排名、近重复片、裁剪与缺失边界"]
    G -->|是| I["核对回答事实、拒答与原文引用"]
    H --> J["逐题比较，查看成本和退步"]
    I --> J
    J --> K["留出题复测，决定是否采用"]
```

| 层次 | 固定什么 | 怎么判断 |
| --- | --- | --- |
| 切分 | 同一份清洗正文和人工标注区间 | 还原全文、区间合法、编号稳定。比较单片证据完整率和重复开销 |
| 检索 | 同一批查询、身份、编码器、排序和 K，按切法分别建库 | 记录 Top-K 覆盖的必要区间、首条有效证据排名及重复占位。大窗口还要在相同输入预算下复测 |
| 回答 | 同一回答模型、提示与证据预算 | 比较输入实际覆盖、事实与引用、缺证据时能否拒答、用量和 P95。逐题记哪些变好、哪些退步 |

**特别注意评分口径。** [retrieval_score](../src/agent_rag/evaluation.py) 的接口按 `doc_id#section` 匹配。纯固定窗口没有章节标签，直接比较会把命中的正文判成漏检。对照固定窗口与章节窗口时，给两者使用相同的人工原文区间，按文档号、版本和位置对齐。

单片完整率强调一片能否读全。检索后还可以计算**联合覆盖率**。先将同一文档、同一版本内实际命中的区间按开始位置排序，合并重叠或相邻区间，再看能覆盖多少必要证据。两个区间之间有缺口时不能直接取最小起点和最大终点。比如 `[40,160)` 和 `[80,200)` 都被送进模型时，合起来能覆盖 C，虽然没有单片独立通过。若其中一片被裁掉，则必须重新计算输入覆盖率。

用 [q15 的双证据示例](evaluation-guide.md#用-q15-手算一次) 做后续检索验证。它同时需要租约条款和执行编号规则。若前 3 名都是同一租约段落的重叠片，另一份文档就会被挤出去。对照较小重叠或检索后的去重，查看第二份来源是否恢复，再比较答案。

## 本节验收与下一步

- [ ] 能手算三个窗口，解释为什么第 4 片 `"9"` 不该生成。
- [ ] 两项固定窗口测试通过，能用区间和重叠信息还原原文。
- [ ] 能复现设备借用实验，指出让 C 失败的实际边界，并在 [实验模板](experiment.md) 记录开销。
- [ ] 能说清单片完整、检索命中、最终输入覆盖和回答正确分别证明什么。

接下来写 [SectionWindow.split](../src/agent_rag/ingestion.py)。先找标题边界，长章节内部再用 `FixedWindow`。如果第二节正文在全文中从 86 开始，局部窗口为 `[3,8)`，对应的全文区间就是 `[89,94)`。重新生成带全文位置的编号，避免两个章节局部起点都是 0 时发生冲突。用 `tests.ingestion_lab.ChunkTests.test_section_uses_document_offsets` 验证。

章节切分测试通过后，进入 [练习 03A · 手写 Embedder.encode 和 cosine](embedding-cosine.md)，用同一批切片对比加入章节标题前后的检索结果。

## 资料与出处

- [Python 官方教程 · 字符串与切片](https://docs.python.org/zh-cn/3.12/tutorial/introduction.html#text) 和 [内置序列类型](https://docs.python.org/zh-cn/3.12/library/stdtypes.html#common-sequence-operations) 用来核对下标、切片与序列操作。
- [LangChain · 递归文本切分器](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter) 介绍长度函数和目标重叠。本节实现使用严格字符步长，不能将这些区间公式直接套到递归分段算法上。
- ApeMind [切分边界指南](https://apemind.ai/docs/guide/chunk-boundaries.html) 和 [问答集验收指南](https://apemind.ai/docs/guide/datasets.html) 提供了检查结构边界和分开评估检索、问答的思路。本文的窗口组合、原文区间和实测数字来自本仓库样本。
