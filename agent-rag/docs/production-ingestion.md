# 生产级 RAG 的文档解析与切分

[项目首页](../README.md) · [架构设计](architecture.md) · [学习计划](learning-plan.md) · [切分实验](#用同一份资料复现实验) · [评测方法](#分层评测与发布)

| 要解决的问题 | 阅读入口 |
| --- | --- |
| PDF、扫描件和表格各用什么 | [框架选型](#框架选型) · [还原阅读顺序](#解析如何恢复文档结构) |
| 怎样保住表头、条件和例外 | [七种切分策略](#切分策略如何选择) · [小片召回与父节回读](#小片召回与父节回读) |
| 已有窗口怎么复用，哪些接口以后再加 | [适配器与代码示例](#如何接入-agent-rag) · [发布前的反例](#发布前做四个反例) |

**先把上一道题答错的原因定位到具体环节。** 打开[设备借用规则](labs/boundary-policy.md)，假设正式成员中的培训讲师借投影仪 6 个自然日。普通成员免费 3 天，讲师额外免费 2 天，超期单价 12 元。正确费用为 `(6 − 3 − 2) × 12 = 12` 元。若系统答了 36 元，先沿着下面三处找证据。

| 你观察到什么 | 应检查的环节 | 下一次改什么 |
| --- | --- | --- |
| 导出的表格里“12”变成了“72”，或投影仪一行错列 | 解析 | 对照原页和单元格，改版面识别或 OCR |
| 解析正确，检索到表格，却看不到讲师额外免费 2 天 | 切分与回读 | 检查例外所在片，尝试相邻合并或按父节回读 |
| 模型实际收到表格和例外，仍按普通成员计算 | 生成与工具 | 核对适用对象、表达式和每条引用，必要时交给计算器 |

建议先用现有 Markdown 跑通检索、引用和拒答。接入复杂资料时，复用框架处理版面、OCR 和表格识别，项目自己控制业务边界、权限、引用和评测。下文的代码均为独立实验或设计示例。当前项目无须安装解析框架即可继续练习 03A。

## 两条处理链路

```mermaid
flowchart TD
    subgraph OFF["离线建库 · 资料或处理规则变化时执行"]
        A["可信清单与文件版本"] --> B["按格式选择解析器"]
        B --> C["标准正文、结构块、原页定位"]
        C --> D["按结构分组，再按 Token 拆分或合并"]
        D --> E["保留原文，渲染检索文本"]
        E --> F{"位置、权限和长度检查通过？"}
        F -->|否| X["隔离异常资料，保留上个可用快照"]
        F -->|是| G["构建向量索引、词法索引与原文映射"]
        G --> H["复核版本和数量后发布快照"]
    end
    subgraph ON["在线问答 · 每次请求"]
        Q["问题、可信身份、快照"] --> R["在授权范围内召回与重排"]
        R --> S["按需回读父节、表头或例外"]
        S --> T{"实际送入的证据够用吗？"}
        T -->|是| U["回答并校验引用"]
        T -->|否| V["在预算内补查，耗尽后说明缺口"]
    end
    H --> R
    H --> S
```

一套文档可以有多种表示。保存原文件和版本便于审计，标准正文用于精确定位，检索文本可以补标题和表头，最终模型输入只放问题所需且用户可读的证据。更新模板通常只需重新渲染并建立对应索引，解析规则改变时还需检查原文位置和标注。

## 框架选型

下表区分了**框架提供的功能**和**在本项目中的使用建议**。框架名链接到官方资料。先选一种接到自己的接口上，用相同资料验证后再决定是否增加第二种。

| 候选 | 官方资料描述的能力 | 适合怎样试用 | 重点检查 |
| --- | --- | --- | --- |
| [Docling](https://github.com/docling-project/docling) | 多格式转换、版面与表格识别、结构化文档、[混合切分](https://docling-project.github.io/docling/concepts/chunking/) | 首个结构化解析适配器。先跑 Markdown，再用真实 PDF 对照 | 阅读顺序、表头、标题层级、资源占用和原页定位 |
| [MinerU](https://github.com/opendatalab/MinerU) | PDF 与扫描件解析、公式、表格、图像及 Markdown / JSON 输出 | 论文、中文报告、复杂双栏资料的第二个候选 | 公式符号、表格行列、图注归属、漏页和部署成本 |
| [Unstructured](https://docs.unstructured.io/open-source/core-functionality/partitioning) | 按格式提取元素，提供 [basic 与 by_title](https://docs.unstructured.io/open-source/core-functionality/chunking) 等切法 | 同时处理 Office、邮件和网页时做对照 | 标题误判、短节合并、分页和超大表格 |
| [LangChain Text Splitters](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter) | 递归分隔符、可替换的长度函数、[Markdown 标题拆分](https://docs.langchain.com/oss/python/integrations/splitters/markdown_header_metadata_splitter) | 手上已有可靠的文本，想快速比较边界策略 | 中文标点、标题剥离、空白变化和位置还原 |
| [RAGFlow](https://ragflow.io/docs/dataset_configuration) | 完整知识库产品，按问答、表格、手册、论文、法规等选择内置解析方式 | 用界面检查切片，观察不同文档模板效果 | 能否复现参数、导出来源，并与自己的权限系统衔接 |
| [Amazon Bedrock Knowledge Bases](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html) | 托管固定、层级和语义切分。层级检索可将命中的子片替换成父片 | 资料允许托管并已有 AWS 基础设施时评估 | 数据驻留、调用费用、实际返回的父片数和可追溯性 |

**自研边界。** 保留 `DocumentLoader`、`FixedWindow` 和 `SectionWindow` 作为便于调试的基线。解析库负责还原元素，自己的适配器只转换类型。每种业务需要自行定义哪些字段必须一起读、何时回查父节、哪些数据需要实时工具查询。涉及保密文件时先用脱敏样本比较本地与托管路径，核对许可证、模型下载和数据流向。

## 解析如何恢复文档结构

同样是 PDF，一页可能有可复制的文本，另一页只有图片。先按页检查文本层、有效字符和阅读顺序，再决定是否 OCR。双栏页面如果把左栏“住宿标准”和右栏“交通标准”交错拼接，后面的切片会携带混乱的上下文。

```mermaid
flowchart TD
    A["Source 携带版本和权限"] --> B{"文件与页面类型"}
    B -->|Markdown 或 HTML| M["识别标题树、列表、代码和表格"]
    B -->|Word 或 Excel| O["读取样式、段落、工作表和单元格"]
    B -->|PDF 或扫描件| P["分析栏位、文本层与页边区域"]
    P --> Q{"当前位置有可用文字？"}
    Q -->|有| N["按区域提取文字"]
    Q -->|无或质量低| OCR["只对需要的区域运行 OCR"]
    N --> R["恢复阅读顺序，关联表格、公式与图注"]
    OCR --> R
    M --> S["规范化正文，记录块与原始位置的映射"]
    O --> S
    R --> S
    S --> V{"关键数字、标题和页码可核验？"}
    V -->|是| W["进入切分"]
    V -->|否| E["保留原始输入，记录页号和错误，换策略复查"]
```

- **清洗顺序**。先保留原件，再生成标准正文。页眉页脚按版面与重复规律排查。遇到重复的单位、表头、保密级别或生效日要先确认含义。去重不能跨越不同租户、权限或生效版本。
- **定位**。`[start,end)` 是标准正文的字符区间。PDF 高亮另存页号和区域坐标，跨页表保留多段映射。Excel 记录工作表与单元格范围。缺页号时保留空值并标记可用的定位方式。
- **异常**。空页、加密文件、缺少 OCR 语言资源、转换超时和缺表头分别计数。失败资料不能当作空文档成功发布。相同输入和解析配置可以复用已校验的产物，权限以当前可信记录为准。

上图是项目建议的处理顺序。实际解析器可参考 [Docling 转换示例](https://docling-project.github.io/docling/getting_started/quickstart/)、[Unstructured 的 PDF 策略](https://docs.unstructured.io/open-source/core-functionality/partitioning) 和 [MinerU 的输出说明](https://github.com/opendatalab/MinerU)。

## 切分策略如何选择

| 策略 | 边界怎样定 | 何时使用 | 最容易漏掉什么 |
| --- | --- | --- | --- |
| 固定字符窗口 | 按 `size - overlap` 推进，切到文末停止 | 建立稳定基线，复现跨边界问题 | 金额与单位、主规则与例外 |
| Token 窗口 | 用目标编码器分词器测量，按预算收缩 | 长段兜底，限制单次编码输入 | 特殊标记、标题、表头也消耗 Token |
| 递归切分 | 依次尝试段落、换行、句号、逗号，最后才硬切 | 无可靠标题的连续文本 | 代码或表格内部可能也有空行 |
| 结构切分 | 根据标题层级、条款、问答对、表格行组切分 | 制度、产品手册、FAQ、源码 | 只有标题的短片，跨页的例外和脚注 |
| 语义切分 | 编码相邻句群，考察余弦距离突增处 | 连续长文缺少明确小节时做对照 | 额外编码成本，否定句、条件句仍可能被拆开 |
| 父子切分 | 以小片召回，用 `parent_id` 定位可读的较大范围 | 一条结论依赖多项条件 | 父片过大、重复回读、权限越界 |
| 混合切分 | 先保结构，再以 Token 限制拆长、合短 | 结构规则清晰且长度差异大的资料 | 合并时跨越章节，增强后超长 |

参考 [LangChain 递归分隔符与中文示例](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter)、[Docling 层级与混合切分](https://docling-project.github.io/docling/concepts/chunking/)、[Bedrock 层级与语义切分](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html)。下面的参数和业务规则是本项目建议的实验起点。

### 如何拆长和合短

```mermaid
flowchart TD
    A["有序结构块"] --> B["按文档版本、授权和标题路径分组"]
    B --> C["取一个自然单元，补上需要的标题或表头"]
    C --> D{"最终编码输入在预算内？"}
    D -->|超长| E{"还有更小的自然边界？"}
    E -->|有| F["表格按行组，正文按段或句，代码按定义"]
    F --> C
    E -->|没有| G["尝试 Token 分窗，无法保留必要上下文则报错"]
    G --> H["复核每片的原文位置和实际 Token"]
    D -->|是| I{"能与同组邻片合并且不超限？"}
    I -->|是| J["合并连续区间，重新渲染并计量"]
    I -->|否| H
    J --> H
    H --> K["输出检索片及原文映射"]
```

- **普通文本**。先试每片 256 或 400 Token。自然边界完整时从零重叠开始。只对被强制拆开的长段试 10% 或 15% 重叠。每次固定其他参数，检查完整率与额外索引量。
- **章节与问答**。短 FAQ 一问一答，正文保留层级路径。例如“员工手册 / 差旅 / 住宿标准”能补足后续片的语境。第一片已含标题时不要重复添加。代码按类、函数与签名组织，围栏内的 `##` 不能被误认作新章节。
- **表格**。表头写明“城市、员工、经理、单位”时，“上海、600、900”这一行才能解释清楚。长表按行组拆分，每组携带单位、列名和必要条件。可把行渲染成“上海，员工 600 元/天，经理 900 元/天”，引用仍指向原表头和该行。若连表头加一行都超限，考虑带行主键的列组或受限查询工具。
- **语义变化**。例如把相邻句群编码成 `vᵢ`，计算 `1 − cosine(vᵢ, vᵢ₊₁)`。用开发集比较不同分位点，保留最小段长、最大预算和禁止拆开的条款组。固定标点或标题已能解决问题时，先记录再增加复杂度。
- **预算**。在[本项目配置](../config/application.toml)中 `240 / 40` 的单位仍是字符。上一节使用的 [BGE 中文模型](https://huggingface.co/BAAI/bge-small-zh-v1.5) 最长 512 Token。按最终渲染结果计量，文档侧含增强文本和特殊标记，查询侧另算检索指令。不要直接把下表的实验参数加进现有 `[chunk]`，当前 [Settings](../src/agent_rag/lab.py) 尚未定义这些字段。

| 单独实验的参数 | 起始值 | 验证目的 |
| --- | --- | --- |
| `max_tokens` / `overlap_tokens` | 400 / 40 | 观察强制拆分的边界和增量开销 |
| `include_headings` / `repeat_table_header` | 开启 | 对比同名章节、跨片行的可解释性 |
| `merge_small_chunks` | 开启 | 同一标题内相邻短片是否值得合并 |
| `child_tokens` / `parent_tokens` | 128～256 / 512～2048 | 子片用于索引，父节仅回读，另按生成预算裁剪 |

### 小片召回与父节回读

例子中，命中“投影仪 3 天、12 元/天”只能确定基本费率。如果问题包含“培训讲师”，还要读到同节的例外。可以让程序自动扩展证据，也可以把回读交给受限 Agent。先对比两者在相同最终输入预算下的表现。

```mermaid
sequenceDiagram
    participant A as 应用或 Agent
    participant R as 授权检索器
    participant P as 原文存储
    participant V as 回答与校验
    A->>R: search_catalog 查询投影仪
    R-->>A: 子片命中、父节标识与版本
    A->>P: read_section 读取标准期限
    P->>P: 复核租户、当前权限和快照版本
    alt 可读且仍有效
        P-->>A: 计日规则、表头、投影仪行、例外与定位
        A->>V: 只发送实际读到并保留的证据
        V-->>A: 讲师借 6 天应付 12 元及原文引用
    else 撤权、缺页或版本不一致
        P-->>A: 不返回不可读正文，区分权限与技术故障
    end
```

同一父节被多条子片命中时去重。如果父节含不可读内容，只能回读授权区间。目录命中不能当成阅读成功。对余额、库存等实时数据，用受限的结构化工具查询，并将查询时间、授权和工具结果单独记录。以上工具为后续设计，[当前 Agent 契约](../src/agent_rag/agentic.py)只定义 `Search` 与 `Finish`。

## 用同一份资料复现实验

三个实验都使用 [boundary-policy.md](labs/boundary-policy.md)，从仓库根目录运行。它是独立样本，未加入 `lab-v1`。前两项按字符比较原文位置，第三项观察 Docling 的结构转换与 Token 预算。**不同单位、不同渲染方式的输出不宜直接排名。**

### 实验一　现有窗口保住例外了吗

只需项目原有环境。沿用 [FixedWindow 实验](fixed-window.md#离线评测实验) 的检查项 C，即从表头到讲师例外结尾的连续原文。上游给定了自然日总数，本项只判断费用证据能否在一片内读完。

```bash
PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
from pathlib import Path
from agent_rag.ingestion import DocumentLoader, FixedWindow, SectionWindow
from agent_rag.models import Source

source = Source("boundary-policy", "v1", Path("agent-rag/docs/labs/boundary-policy.md"),
                "培训设备借用规则", "lab", "public", "2026-12-30")
doc = DocumentLoader().load(source)
# 这是离线标注，只用来判分，切分器看不到这些答案区间。
a = doc.text.index("| 设备类型")
end = "超期单价不变。"
b = doc.text.index(end, a) + len(end)
print("C", (a, b))
for splitter in (FixedWindow(120, 0), SectionWindow(FixedWindow(120, 0)),
                 FixedWindow(120, 65)):
    chunks = splitter.split(doc)
    assert all(c.text == doc.text[c.start:c.end] for c in chunks)
    ok = any(c.start <= a and b <= c.end for c in chunks)
    print([(c.start, c.end) for c in chunks], sum(len(c.text) for c in chunks), ok)
PY
```

本机实测，C 位于 `[59,174)`，共 115 个字符。

| 切法 | 原文区间 | 累计字符 | 一片完整包含 C |
| --- | --- | ---: | --- |
| 固定 120 / 0 | [0,120) [120,202) | 202 | 否 |
| 先分节，再按 120 / 0 | [0,20) [20,140) [140,176) [176,202) | 202 | 否 |
| 固定 120 / 65 | [0,120) [55,175) [110,202) | 332 | 是 |

第二组已经分开了“标准期限”和“归还”，但前一节内部仍在第 140 个字符处截断。第三组靠重叠解决了这道题，多编码了 130 个字符。下面只改变边界选择方式。

### 实验环境　可选解析依赖

实验二、三复用仓库根目录的 `.venv` 和 Transformers 5。先按 [RAG 安装说明](../README.md#现在能跑什么)同步依赖。只在做这两项实验时补装下面的解析包，它们没有写入工作区锁文件，精确同步后可能需要再次安装。按 [Docling 的安装说明](https://docling-project.github.io/docling/getting_started/installation/)核对格式依赖。本例只解析本地 Markdown，未配置 PDF、OCR 或图像模型。

```bash
# 从仓库根目录运行，保留当前工作区的 Transformers 版本。
uv pip install --python .venv/bin/python 'langchain-text-splitters==1.2.0' \
    'docling-slim[format-web,feat-chunking]==2.159.2' \
    'docling-core==2.110.0' "transformers==$(.venv/bin/python -c 'import transformers; print(transformers.__version__)')"
uv pip check --python .venv/bin/python
```

### 实验二　用递归切分减少硬切

对照 [LangChain 递归切分 API](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter)。保留分隔符和空白，在不重叠的情况下就能用累积长度还原文档位置。

```bash
.venv/bin/python -B - <<'PY'
from pathlib import Path
from langchain_text_splitters import RecursiveCharacterTextSplitter

text = Path("agent-rag/docs/labs/boundary-policy.md").read_text(encoding="utf-8")
splitter = RecursiveCharacterTextSplitter(
    chunk_size=120, chunk_overlap=0, length_function=len,
    separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
    keep_separator="end", strip_whitespace=False,
)
pieces = splitter.split_text(text)
# 本实验无重叠且不剥离空白，拼回全文后再核对边界。
assert "".join(pieces) == text
print([len(p) for p in pieces])
print([p for p in pieces if "| 投影仪" in p])
PY
```

本机输出的长度是 `[59, 117, 26]`。第二片 `[59,176)` 同时包含表头、行、例外，累计仍是 202 个字符。将表格加长到超过 120 字再重试，观察哪些行失去表头。递归分隔符碰巧适合这份资料，不能保证所有表格完整。

### 实验三　Docling 解析与混合切分

先运行 `./agent-rag/infra/setup_bge.sh` 准备[固定版本 BGE](https://huggingface.co/BAAI/bge-small-zh-v1.5/tree/7999e1d3359715c523056ef9478215996d62a620)。已做过 [Embedding 教程](embedding-cosine.md#实现本地编码器)的同学可以直接复用本地目录。本实验只加载分词器，便于观察切分预算与最终编码长度的差别。

下面按 [DocumentConverter 官方示例](https://docling-project.github.io/docling/getting_started/quickstart/)和 [HybridChunker 配置示例](https://docling-project.github.io/docling/_generated/examples/hybrid_chunking/)编写。

```bash
HF_HUB_OFFLINE=1 PYTHONPATH=agent-rag/src .venv/bin/python -B - <<'PY'
from pathlib import Path
from agent_rag.lab import load_settings
from docling.document_converter import DocumentConverter
from docling.datamodel.base_models import InputFormat
from docling.chunking import HybridChunker
from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
from transformers import AutoTokenizer

# 只打开本地 Markdown。先人工核对表格的行列关系。
path = Path("agent-rag/docs/labs/boundary-policy.md")
converter = DocumentConverter(allowed_formats=[InputFormat.MD])
doc = converter.convert(path).document
assert len(doc.tables) == 1
print(doc.export_to_markdown())

# 用编码阶段同一份词表。演示把预算调小，让边界容易观察。
model_dir = load_settings(Path("agent-rag")).embedding.model_dir
tok = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
for limit in (100, 140):
    counter = HuggingFaceTokenizer(tokenizer=tok, max_tokens=limit)
    splitter = HybridChunker(tokenizer=counter, merge_peers=True)
    for i, part in enumerate(splitter.chunk(dl_doc=doc), 1):
        # 这里已补标题。保留 part.meta 的来源映射，避免在检索层再次拼标题。
        rendered = splitter.contextualize(chunk=part)
        # 单独观察切分器计数和最终模型计数，识别特殊标记带来的差额。
        actual = len(tok.encode(rendered, add_special_tokens=True))
        print(limit, i, counter.count_tokens(rendered), actual, repr(rendered))
        if actual > 512:
            raise ValueError("请按最终输入重新切分，禁止静默截断")
PY
```

**先检查解析，再比较边界。** 本机得到一张表，表头与投影仪的 `3`、`12` 均正确。切分后的表格转换成带列名的文字。以下是本样本在上述环境的观察结果。

| Docling 预算 | 切分器对各片的计数 | 加特殊标记后的各片长度 | 费率和讲师例外 |
| ---: | --- | --- | --- |
| 100 | 99、52、36 | 101、54、38 | 表格在第 1 片，例外在第 2 片 |
| 140 | 131、36 | 133、38 | 同在第 1 片 |

这里两处数字值得在调试器里观察。

1. 设置 100 时第一片进入 BGE 会占 101 个 Token。这个例子中切分器数到 99，最终编码还要加两个特殊标记。若业务要求最终不超过 100，就要预留开销并在发送前复核。模型本身的 512 上限仍是另一项约束。
2. 设置 140 时例外与表格同片，但这只能说明有机会一次读全。还需通过检索、组装和问答验证。Docling 重新排版了表格，不能把渲染文本长度当作原文件偏移。

切换到 PDF 时，按官方说明核对完整 `docling` 的依赖与工作区锁定版本，安装后允许 PDF 输入，例如 `DocumentConverter().convert(Path("employee.pdf")).document`。先以有权限的代表性页面检查页数、阅读顺序、单元格与图注，再考虑批量下载模型及离线部署。此处给的是扩展步骤，表中成绩只来自 Markdown。

## 如何接入 agent-rag

### 当前接口和未来边界

[ingestion.py](../src/agent_rag/ingestion.py) 已提供 `DocumentLoader.load` 和两种窗口。`Splitter.split(Document)` 返回 `tuple[Chunk, ...]`，`IndexBuilder.build` 仍留给练习 03D。先保持这一条可调试的路径，等确有第二种解析器时再扩展。

| 部件 | 保留的职责 | 扩展时增加什么 |
| --- | --- | --- |
| `Source`、`Document`、`Chunk` | 来源、权限、标准正文、可回查区间 | 独立关联块位置、标题路径、表头与父节 |
| `DocumentParser` | 新协议，按可信文件类型选择适配器 | Markdown 可复用现有加载器。Docling 或 MinerU 直接解析原始文件 |
| `Chunker` | 新协议，根据结构块选边界 | 旧 `Splitter` 接收 `parsed.document`，新策略还能读取 `parsed.blocks` |
| `IndexBuilder` | 唯一负责构建和发布整批索引 | 按原顺序编码检索文本，检查数量、维度、有限值、版本与定位 |
| `Retriever` 与回答器 | 在授权快照召回并核验引用 | 子片指向父节，合成标题或表头指回各自的原文位置 |

下面是**建议的类型定义**。只在文档中演示。沿用 [models.py](../src/agent_rag/models.py) 的 `Document` 和 `Chunk`，避免给两种窗口引入框架专用类型。

```python
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from agent_rag.models import Chunk, Document, Source

class BlockType(StrEnum):
    TITLE = "title"
    PARAGRAPH = "paragraph"
    TABLE = "table"
    LIST = "list"
    CODE = "code"
    IMAGE = "image"
    FORMULA = "formula"

@dataclass(frozen=True)
class DocumentBlock:
    block_id: str                   # 同一文档版本内稳定，重复标题也要能区分
    kind: BlockType
    headings: tuple[str, ...]       # 从章到节的标题路径
    start: int                      # 相对于标准正文，含起点
    end: int                        # 不含终点，正文用 document.text[start:end] 取回
    pages: tuple[int, ...] = ()     # 无页码留空，跨页可关联多页

@dataclass(frozen=True)
class ParsedDocument:
    document: Document              # 保留 source、正文及原有权限
    blocks: tuple[DocumentBlock, ...]  # 按阅读顺序排列

@dataclass(frozen=True)
class IndexEntry:
    chunk: Chunk                    # 原文视图，仍满足左闭右开区间约定
    embedding_text: str = field(repr=False)  # 增强后的检索视图，不直接记日志
    block_ids: tuple[str, ...]      # 正文、补充表头等各自的来源
    parent_id: str | None = None    # 用于回读，不能单凭这个编号授予访问权限

class DocumentParser(Protocol):
    def parse(self, source: Source) -> ParsedDocument: ...

class Chunker(Protocol):
    def split(self, parsed: ParsedDocument) -> tuple[IndexEntry, ...]: ...
```

### 一篇文档怎样进入索引

下面的函数只准备**一篇文档**的输入，供将来的 `IndexBuilder.build` 调用。把它与上一段放在同一个模块。渲染只改变 `embedding_text`。如果表头与某行在原始资料中不相邻，要保留两段位置。最终回答逐一核对原表头与行。

```python
def prepare(source: Source, parser: DocumentParser,
            chunker: Chunker) -> tuple[IndexEntry, ...]:
    parsed = parser.parse(source)
    doc = parsed.document
    if doc.source != source or not doc.text.strip():
        raise ValueError("解析后来源改变或正文为空")

    # 先检查块映射，避免后面引用一个不存在的表头或错误的文档版本。
    ids = set()
    for block in parsed.blocks:
        if not block.block_id or block.block_id in ids:
            raise ValueError("缺少块编号或编号重复")
        if not 0 <= block.start < block.end <= len(doc.text):
            raise ValueError("文档块越界")
        ids.add(block.block_id)

    entries = chunker.split(parsed)
    if not entries:
        raise ValueError("该文档没有可索引内容")
    for entry in entries:
        c = entry.chunk
        if c.source != source or not 0 <= c.start < c.end <= len(doc.text):
            raise ValueError("切片来源或范围错误")
        if c.text != doc.text[c.start:c.end]:
            raise ValueError("切片无法还原原文")
        if not entry.block_ids or not ids.issuperset(entry.block_ids):
            raise ValueError("检索文本缺少可回查的块")
        if not entry.embedding_text.strip():
            raise ValueError("检索文本为空")
    return entries
```

接下来检查每条检索文本的实际 Token，按批执行 `embedder.encode(texts, is_query=False)`。收齐全部来源后校验片号唯一、顺序和向量空间，最后一次性发布。`prepare` 只做结构检查，无法证明列名和行的语义匹配。原页区域、表头映射和父子关系也需要随版本保存。现有 `IndexWriter.replace` 只接收片段和向量，若采用新设计，需要扩展快照存储，避免元数据在发布时丢失。

### 按需拆分目录

未来若把 `ingestion.py` 迁成同名包，可在 `__init__.py` 重新导出旧接口，让已有测试继续导入。以下目录均为演进建议。

```text
agent_rag/
  ingestion/
    __init__.py           对外入口
    loader.py             Markdown 与 TXT 读取
    models.py             文档块、结构化文档和索引输入
    parsers/              协议与格式适配器
    chunking/             固定窗口、章节、递归和混合策略
    validation/           原文映射、结构、Token 与批次检查
    pipeline.py           IndexBuilder 统一编排与快照发布
  embedding/              编码器和分词器
  retrieval/              授权召回、融合、重排与父节读取
  evaluation/             标注、指标与回归
```

由应用装配解析器与切分策略，检索器不依赖第三方的文档对象。只有一种确定格式时，直接注入一个实现即可。

## 分层评测与发布

先固定一批带原页、人工标注和访问范围的样本。把扫描页、双栏论文、跨页表格、重复标题、公式、代码围栏、普通文档分别分组。相同文档的改写题放在同一数据分区，调参时留出未看过的资料。

| 层次 | 固定输入和检查方法 | 指标或通过条件 |
| --- | --- | --- |
| 解析 | 对照原页标注的文字、块顺序、标题、关键数字与单元格 | CER 为插入、删除、替换次数之和除以标注字符数。另报标题 F1、顺序正确的标注块对比例、单元格值及所属行列均正确的比例、漏页率和每页耗时 |
| 切分 | 冻结同一份解析产物，标出每题必须共同出现的区间或单元格 | 原文可还原率、有效正文覆盖率、单片证据完整率、跨章节错误率、超长率与重复开销 |
| 检索 | 固定题集、授权、编码器、查询方式、K 和重排设置 | Recall@3、MRR@3、所需证据全部进入前 3 的比例。无答案题单列 |
| 回读和生成 | 对比命中、实际读回、最终发送、最终引用的四组编号 | 最终证据覆盖、答案正确率、引用支持率、拒答正确率、越权次数 |
| 运行与更新 | 相同机器与预算，重复导入、撤权、删除、模拟部分失败 | 构建时间、失败率、向量行数、P95、每题费用、旧引用是否失效 |

**统一分母。** 正文覆盖率按区间并集覆盖的有效字符数除以全部有效字符数。重叠不能增加覆盖率。原文重复开销按 `(各片原文长度之和 − 区间并集长度) / 区间并集长度` 计算，增强前缀单独记 Token。空标注、空文档和零分母应单列异常或不适用。父子检索分别报告“小片单独覆盖”和“回读后实际覆盖”，不能把两项混在一起。

**跨策略公平比较。** [20 题集](../examples/questions.csv)用 `doc_id#section` 作标注，固定窗口的 `section` 为空。比较不同切法之前，先把标准答案映射到冻结正文的证据区间，按来源版本和区间覆盖判定。跨解析器导致正文不同的场景，先对齐原页或单元格标识，禁止直接比较两个版本的字符下标。

| 实验 | 本轮唯一变化 | 要留的结果 |
| --- | --- | --- |
| P1 | 固定原文件，更换 Docling、MinerU 或 Unstructured | 按版式列出错字、错列、漏页和失败文件 |
| P2 | 固定解析产物，依次测试固定、章节、递归、混合与语义切分 | 每种策略的区间预览、丢失的字段和成本 |
| P3 | 固定子片和排序，只打开父节回读 | 回读前后证据差异、增加的输入量与退步题 |
| P4 | 固定回答器、问题和最终输入预算，比较入选方案 | 逐题正确性、引用、拒答、延迟和已知费用 |

每次写一份[实验记录](experiment.md)，补上解析器及 OCR 模型版本、文档版本、渲染模板、切分参数、分词器版本和失败页。本地[标题实验](labs/embedding-evaluation.md)中，加入章节标题将 15 道可答题的全部证据进入前 3 的题数从 14 提到 15。这只支持该批教学资料的标题选择，不能推断 PDF 识别准确率或最终问答通过率。

### 发布前做四个反例

1. 在副本把讲师额外免费 2 天改成 1 天。重新导入后，讲师借 6 天应从 12 元变成 24 元，普通成员仍为 36 元。
2. 让一个批次少返回一条向量，或让表格缺少来源块。新快照不能发布，上一版可读数据保持完整。参见 [IndexTests](../tests/ingestion_lab.py)。
3. 命中子片后撤权，再尝试回读父节、打开引用和访问缓存。所有入口都要拒绝当前无权访问的正文。
4. 问“投影仪损坏赔多少”。只有超期费时应说明资料不足。解析器崩溃、OCR 超时和无权访问需在内部诊断记录中分开。

**验收建议。** 越权、失效引用仍可读、无法还原原文、静默截断和半份索引发布都应阻止上线。其余质量和成本阈值在实验前按场景约定。完整题目与计分细节见[切分边界实验](evaluation-guide.md#切分边界实验)与[单元验收表](evaluation-guide.md#把各个单元分开验收)。

## 资料与实验出处

- 框架行为和 API 以各段链接的官方资料为准。切分后查看、调整和重新索引的学习思路可对照 ApeMind [切分边界](https://apemind.ai/docs/guide/chunk-boundaries.html)和[问答集验收](https://apemind.ai/docs/guide/datasets.html)。
- 设备借用制度为仓库内虚构样本。三个实验的数据来自本地 Python 3.12 复跑，不含外部付费模型请求。P1～P4 是下一阶段实验计划。
- 流程图、业务示例、接口草案和验收建议按本项目设计编写。接下来可回到 [03A 编码与余弦](embedding-cosine.md) 或 [八周计划](learning-plan.md)。
