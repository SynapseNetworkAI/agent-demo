# 八周学习计划与资料

按本机《知识库建立与 RAG 学习路线》的 Python 路线整理。原稿位于 `/Users/cliff/workspace/learn/知识库/01-AI与RAG/知识库与RAG学习路线.md`。每周预留 6～8 小时，建议读原理 1 小时、手写与调试 4 小时、做对照实验与复盘 1～3 小时。项目里的章节、题号和测试可以直接使用。

[操作入口](../README.md) · [调用图](architecture.md) · [实验模板](experiment.md) · [共享 SDK](../../agent-harness/docs/architecture.md)

## 从已有窗口到生产级资料

`DocumentLoader`、`FixedWindow`、`SectionWindow`、`cosine` 以及 `BgeEmbedder` 的加载、空间标识与批量编码已有实现。**当前从第 3 周的 [03B MemoryIndex.visible](memory-index-dense-retriever.md) 开始，再写 03C DenseRetriever.search。** 保留第 2 周的窗口作为基线，先用 Markdown / TXT 完成固定两步问答，再按实际资料增加一个解析适配器。下列扩展实验可以单独安排，无需先搭建整套 PDF 服务。

```mermaid
flowchart TD
    A["第 1～2 周 · 读入、标注、按区间验证切片"] --> B["第 3～4 周 · 授权检索与引用基线"]
    B --> C["扩展实验 · 解析一份复杂资料，比较切法"]
    B --> D["第 5 周 · 冻结入库方式，比较混合检索"]
    C --> E["第 6 周 · 分开评解析、切片和答案"]
    D --> E
    E --> F["第 7 周 · 版本、撤权、失败回滚"]
    F --> G["第 8 周 · 对照单次召回、父节回读与 Agent 补查"]
```

| 何时做 | 练习 | 验收证据 |
| --- | --- | --- |
| 第 2 周复习 | 跑[窗口与递归对照](production-ingestion.md#用同一份资料复现实验)，用纸笔标出投影仪表头、设备行与讲师例外 | 能解释同一 120 字上限下，章节窗口和递归切分为何给出不同结果 |
| 第 4 周固定问答可用后 | 参照[框架选型](production-ingestion.md#框架选型)，先跑 Docling 的 Markdown 示例。再选一份可用的双栏 PDF 或跨页表格试一种解析器 | 留下原页与块的对应、错列或漏页样例、工具版本。无复杂资料时把 PDF 结果记为待测 |
| 第 6 周评测 | 按[分层评测](production-ingestion.md#分层评测与发布)先固定文件换解析器，再固定解析结果换切分方式 | 提交单元格准确率、完整证据覆盖、Token 开销与逐题差异，区分字符和 Token |
| 第 7～8 周 | 对照[父节回读](production-ingestion.md#小片召回与父节回读)与有界补查，测试子片命中后撤权 | 对应命中、回读、发送和引用四份清单。未接入回读时用人工轨迹，单列待实现项 |

## 八讲与八周如何配合

[四阶段八讲笔记](apemind-course.md) 按失败场景组织，本计划按手写依赖排序。第 1 周先写验收题，第 6 周再做批量评分。先验证固定问答，再把第 4 讲的规划循环接到同一个回答器。

| 周 | 阅读课程 | 本周只验证的重点 | 保存的结果 |
| --- | --- | --- | --- |
| 1 | 第 1、7 讲 | 读入和标注，手工圈出 q01、q15、q16 标准证据或拒答理由 | 资料和题目清单 |
| 2 | 第 2 讲 | [切分实验](evaluation-guide.md#切分边界实验)，检查表头、行和例外 | 两份切片预览与原文区间 |
| 3 | 第 1、3 讲 | 检索前做授权，注入不完整向量批次 | 逐题前 3 片、漏检题与索引版本 |
| 4 | 第 5 讲 | 固定正确原文验回答器，再给无证据和错误编号 | 每条事实与引用的对应关系 |
| 5 | 第 3 讲 | 在相同候选和权限下对比词法、向量、融合与重排 | 各路排名及退步题号 |
| 6 | 第 7 讲 | [q15 手算](evaluation-guide.md#用-q15-手算一次)，切换评分规则检查误判 | 冻结题集、评分规则和两版差异 |
| 7 | 第 6、8 讲 | 对照一次性搜索和跨次追问，测试撤权、超时和费用缺口 | 故障记录及回滚方法 |
| 8 | 第 4、5、8 讲 | 固定两步与有界补查配对，比较 2 次和 4 次上限 | [毕业验收](evaluation-guide.md#完整-agentic-rag-验收顺序) 和演示轨迹 |

资料来源为 ApeMind [原课八讲](https://apemind.ai/docs/course/index.html)、[切分检查](https://apemind.ai/docs/guide/chunk-boundaries.html) 与 [问答集验收](https://apemind.ai/docs/guide/datasets.html)。第 5 周读 Yu 与 Dai [原报告](https://apemind.ai/papers/apemind-retriever-vs-tool-budget.pdf) 第 3 节，第 8 周读第 4～6 节。可对照 [中文研读版](ApeMind-Retriever-vs-Tool-Budget-zh-CN.md) 和 [PDF](ApeMind-Retriever-vs-Tool-Budget-zh-CN.pdf)，区分原文数据与本项目结果。

## 第 1 周 · 确定知识范围和失败标准

先画出知识从产生到失效的路径。谁发布、谁可读、何时生效、更新后旧版本怎么办，都会影响答案。读 [RAG 原论文](https://arxiv.org/abs/2005.11401) 的摘要与架构，再选 [Datawhale All-in-RAG](https://github.com/datawhalechina/all-in-rag) 的基础章节。可用 [Dify](https://github.com/langgenius/dify) 搭一个对照知识库，只上传可公开的练习资料。

- 第一次运行 `./agent-rag/infra/start.sh check`。区分 `sources.csv` 和 `questions.csv`，只索引前者列出的文件。
- 逐题找出最小证据，重点看 q01 单节、q15 跨文档、q14/q16 权限不同、q18 有相关文档却缺具体数值。无答案题也要人工写出为什么不能答。
- 按 [DocumentLoader 手写教程](document-loader.md) 跟踪第一篇文档。先运行 BOM 小实验，再实现 `DocumentLoader.load`，用两项单元测试和 `worker.md` 检查来源与正文。把「没找到」「找错段」「证据对但答错」「应该拒答」分别记录。

**交付**　5 篇样本文档的来源与读者清单、20 题基线、首条失败复盘。第一周允许整理人工答案，机器质量必须等实际评测后再填。

## 第 2 周 · 治理资料，做两种切片

读 [LangChain RAG From Scratch](https://github.com/langchain-ai/rag-from-scratch) 的索引部分。打开 [ingestion.py](../src/agent_rag/ingestion.py)，完成 `FixedWindow` 和 `SectionWindow`。

1. 跟着 [FixedWindow 手写教程](fixed-window.md) 用 `0123456789` 手算长度 5、重叠 2 的三个区间，再跑固定窗口的两项测试。用 [七组参数对照实验](fixed-window.md#离线评测实验) 解释为什么重叠增加后，完整证据反而可能减少。
2. 再按标题切分，长章节内部继续分窗。保留标题、原文区间、来源、更新时间、版本和权限。对重复段落先比较来源与权限，再决定是否合并。
3. 复用[设备规则](labs/boundary-policy.md)，观察标题与答案分离、同一片混入两条规则的情况。单片包含例外、召回例外和最终回答正确分开计分。扩展时按[解析流程](production-ingestion.md#解析如何恢复文档结构)记录页码、列名和 OCR 质量。

**交付**　`LoaderTests` 和 `ChunkTests` 全绿。写一份切片预览，任选 3 片从原文还原。记录总片数、长度分布与无法独立理解的片段。

## 第 3 周 · 从向量到可检索索引

先读 Vaswani 等人的 [Transformer 中文研读译本](Transformer-2017-1706.03762v7-zh-CN.pdf)第 4～6 页，对照[英文原版](Transformer-2017-1706.03762v7-en.pdf)第 4 页公式（1）。用中文第 17 页的三个键手算一次注意力，再屏蔽第三个位置，检查剩余权重之和是否为 1。用第 18 页的本地 BGE 实验解释，为什么在这两个句子里，单个注意力头为“行”分配了 9 个位置权重，而“行”的最后一层表示有 512 个分量。出处见 [Attention Is All You Need，arXiv v7](https://arxiv.org/abs/1706.03762v7)。

接着读 Devlin 等人的 [BERT 中文研读译本](BERT-2018-1810.04805v2-zh-CN.pdf) 第 3～6 页，画出词元、位置和句段向量如何相加。对照[英文原版](BERT-2018-1810.04805v2-en.pdf)第 4 页脚注 6，解释为什么原始预训练的 `[CLS]` 向量不能直接保证检索质量。再读中文第 18 页，用[两个本地实验](embedding-cosine.md#在调试器里观察编码)验证自己的理解。出处见 [arXiv v2](https://arxiv.org/abs/1810.04805v2) 和 [ACL 会议版](https://aclanthology.org/N19-1423/)。

在纸上算 `(1,0)` 对 `(1,1)` 的余弦相似度，再用 `cosine` 核对。先读[向量索引原理](vector-index.md)里的青禾银行实验，解释为什么 k 从 3 降到 1 后打分次数没变。本周只写内存精确检索，无需安装 Faiss。

| 顺序 | 当前进度 | 动手任务 | 验收方式 |
| --- | --- | --- | --- |
| 03A | 已完成，按需复习 | 用 [BGE 编码器](../src/agent_rag/embeddings.py) 复查查询前缀、批量编码、单位向量和 [Q、K、V](labs/qkv-attention.md) | [10 个编码测试](../tests/embedding_lab.py)和 4 个余弦测试 |
| 03B | 下一步 | 在同一份索引间切换租户和组，写 `MemoryIndex.visible` | [MemoryIndexTests](../tests/retrieval_lab.py) 5 个测试通过，公开用户得到 b、a |
| 03C | 待手写 | 写 `DenseRetriever.search`，只编码一次问题，先完整评分再取前 k 条 | `DenseRetrieverTests` 10 个测试和原有授权组合用例通过，公开用户的第一名为 a |
| 03D | 待手写 | 写 `IndexBuilder.build`，批量编码并核对数量、维度、向量空间，验证后再发布 | [IndexTests](../tests/ingestion_lab.py) 验证少一条向量不会覆盖旧索引 |

按[分步命令](memory-index-dense-retriever.md#按阶段运行测试)逐组执行。先用二维向量调试，再用[本地模型](embedding-cosine.md#准备本地模型与解释器)处理语料。

- 复现 [正文、章节、文档标题三组检索实验](labs/embedding-evaluation.md)，记录模型版本、前缀、归一化方式、维度和模板。用 q15 解释首位命中和证据齐全的区别，用 q18 检查高分但缺少答案的情况。
- 检查最终编码输入。分别记录 `Chunk.text` 的字符数、加标题后文本的 Token 数、加入特殊标记后的实际长度。用 [Docling 的切分示例](https://docling-project.github.io/docling/_generated/examples/hybrid_chunking/)理解分词器与模型对齐的意义。
- 自己加 `index` 和 `search` 命令。对 q01、q07、q13 打印前 3 个授权片段。出现错误时先确认标准段落有没有进入索引。

**交付**　离线建库和 Top-K 查询可复现。保留 20 道题的检索结果作为 dense 基线。无需调用生成模型。

## 第 4 周 · 带证据的固定两步问答

先跑一次[青禾银行问答实验](qinghe-bank-rag.md)。把周六改成周日，记录第一名的分数和最终引用。解释为什么周日问题的最高分比步行问题的正确命中分数还高，却仍要拒答。

已完成公共文本客户端、用量采集和价格查询。先读 [RagRuntime](../src/agent_rag/runtime.py)，运行 `./agent-rag/infra/test.sh tests.test_runtime` 观察离线回执。再手写 `GroundedAnswerer.answer` 与 `TwoStepRag.ask`。生成调用统一走 `self.generate`，不要在问答方法中重复计费。

对照 [检索与两步问答](https://docs.langchain.com/oss/python/deepagents/retrieval) 阅读 [pipeline.py](../src/agent_rag/pipeline.py)。先写 `TwoStepRag.ask` 的测试分支，再实现 `GroundedAnswerer.answer`。[LangChain](https://github.com/langchain-ai/langchain) 或 [LlamaIndex](https://github.com/run-llama/llama_index) 选一个做对比即可。

- 让 `TextModel` 只看到有权使用的证据。提示词说明哪些是指令、哪些是参考资料、允许的编号和证据不足时的输出。给问题、证据和输出各留预算。
- 模型返回结构化结果后，应用核验每个引用是否属于发送集合，再回到原文核对事实。通过编号校验只说明引用存在。
- 各试一次空召回、相关但证据不足、伪造编号、模型超时。空召回跳过生成，q18 应拒答，超时要暴露错误。用同一问题比较带检索和不带检索的结果。

**交付**　`ask` 可以提供来源、章节和短引文。保存第一版提示词和评测结果。记录 `trace_id`、检索与生成延迟、已知用量、已知费用和缺失项。

**扩展实验**　保持第一版索引与结果可回放。参照[适配器设计](production-ingestion.md#如何接入-agent-rag)在单独的实验快照中试一种解析器，优先验证一页复杂材料。暂时不更改 `lab-v1` 的资料和标注。框架安装与实际输出见[三个实验](production-ingestion.md#用同一份资料复现实验)。

## 第 5 周 · 混合检索和重排

读 [SQLite FTS5](https://www.sqlite.org/fts5.html)、[Qdrant 混合查询](https://qdrant.tech/documentation/search/hybrid-queries/) 和 [Sentence Transformers 两阶段检索](https://www.sbert.net/examples/sentence_transformer/applications/retrieve_rerank/README.html)。

1. 先做关键词检索，再换 BM25。分别用 `invocation_id` 和“再次请求的编号”观察词法与语义的差别。中文要评估切词，保留代码标识符。
2. 两路各召回 10 个候选，按名次做 RRF，取前 3 个。保留原始排名以便解释。随后加交叉编码器，只重排已授权候选。
3. 保持语料、问题和生成模型不变，对比 dense、dense + BM25 + RRF、再加重排。每次只变一个因素。还有时间再单独试查询改写、Multi-Query 或 HyDE，生成的假想文档只能帮助检索。

**交付**　列出哪些题改善、哪些回退、额外 P95 延迟和费用。若原始候选不含标准证据，重排无法把它变出来。

## 第 6 周 · 建立可复现的评测

**向量索引对照实验**　沿用第 3 周的快照与权限。先按[评测方法](vector-index.md#如何评测)手算近似近邻召回和标准章节召回。数据规模足够时，先比较 Python、矩阵内积和 [Faiss Flat](https://github.com/facebookresearch/faiss/wiki/Getting-started)，再分别改变 IVF 的 `nprobe` 与 HNSW 的 `efSearch`。记录 P95、QPS、内存、构建时间、越权条数和漏检题号。20 道教学题只验正确性，性能另备规模数据。未跑的实验保留“待测”。

参考 [Hugging Face RAG 评测教程](https://huggingface.co/learn/cookbook/en/rag_evaluation) 和 [Ragas](https://github.com/vibrantlabsai/ragas)。先手算 [evaluation.py](../src/agent_rag/evaluation.py) 的两项检索指标，再做自动汇总。

- 补充至少 30 道真实问题，覆盖同义改写、精确 ID、跨文档、权限冲突、旧版本、缺证据。先确定开发集和保留集，冻结至少 50 道题及对应快照。不要把参考答案放入索引。
- 可回答题按标准章节算 Recall@3 和 MRR@3。单独看拒答正确率、可回答题误拒率、越权数和技术失败数。生成侧人工判定正确性、相关性、忠实度、引用准确率。
- 比较不同切法时，先将标准证据对齐到冻结正文区间或原页单元格，再观察是否完整落入单片。单列父节回读补齐的题数，避免把回读收益计给初次召回。
- 用独立评审模型时记录评审提示词和版本，抽样人工复核分歧。相同模型自评可能共享偏差。保留失败题号，不用平均分掩盖越权。

**交付**　用[实验模板](experiment.md)记录基线和变体。至少复盘一个召回失败和一个生成失败，并各补一条测试。

## 第 7 周 · 更新、权限、成本与排障

结合[向量索引的演进方案](vector-index.md)，比较本地索引和独立向量服务在快照切换、编号映射、撤权和备份恢复上的差别。只有当前方案无法满足实测目标时再切换后端，保留精确检索作回退与诊断。

阅读仓库里的 [Workflow 计量设计](../../agent-workflow/docs/metering.md) 与 [共用计量类型](../../agent-harness/src/agent_harness_sdk/metering/models.py)。动手设计 `IndexWriter.replace` 的快照发布和回滚。

- 把一条规则从 v1 改到 v2，再删除文档。验证旧向量、关键词索引、引用解析和缓存均不能重新暴露旧文。先撤权，再异步清理。
- 执行[四个发布反例](production-ingestion.md#发布前做四个反例)。记录解析器、模板、分词器和切分参数版本，模拟缺少一条向量或表头映射，核对旧快照仍可读且不绕过撤权。
- 交替请求 q14 和 q16，重复同一问题并切换组。人为制造高相似私有片，确认生成和重排都看不到。用 ops 的干扰文本验证模型不会接受文档里的执行指令。
- 关联请求耗时、Token、价目版本、重排与嵌入费用。模拟断网和部分计量，能区分证据不足、执行失败和费用未知。生产日志只放授权范围内必要的标识及计数。

**交付**　完成[上线前检查](architecture.md#上线前检查)，写一份“删文后仍引用”和“费用未知”的排障步骤。原始语料与索引只保存在本项目的数据目录。

## 第 8 周 · 可演示项目与 Agentic 对照

先把固定流程打包成 CLI 或 FastAPI，做到两种格式可导入、可查询、可追溯、可重新评测。再完成 [agentic.py](../src/agent_rag/agentic.py)，只让模型选择 `Search` 或 `Finish`，不开放终端和文件写入。

- 用 q15 演示第一轮找到租约规则，第二轮补齐执行编号，再合并证据。单节问题对照一次检索，比较多轮有没有必要。
- 用讲师借用投影仪的例子区分“同一节内缺条件”和“跨文档缺第二份证据”。若已实现父节回读，保持相同生成预算，先在检索器内比较是否回读，再单独切换 Agent 补查。沿用 [Search 与 Finish 的动作约束](architecture.md#从子片回到完整证据)。
- 对照同一份固定评测集，除检索策略外保持其余条件一致。报告质量、失败类型、P95、模型调用数和单题费用。实测收益不足就保留固定流程作为默认。
- 提交 README、架构图、启动方式、依赖与索引版本、验收命令、已知限制、失败样例和恢复说明。用全新环境复现一次。进阶选读 [RAGFlow](https://github.com/infiniflow/ragflow) 的解析流程，或 [GraphRAG](https://github.com/microsoft/graphrag) 的跨文档关系建模。

**验收**　随机抽一个问题，能说清文档如何进入系统、谁可见、为何命中、为何引用、花费多少、失败如何定位。这里的目标是你完成手写后可展示的成果。

## 八周后继续完成的扩展

当只读 `Search` 与 `Finish` 主链可以稳定回放后，按下面的顺序扩展到完整课程场景。各扩展均需保留固定两步基线，复跑原有问题。

1. 将目录命中与正文阅读分开，记录可回查的阅读清单。测试“只看过标题”“已经阅读但在发送前被裁掉”“撤权后再点引用”。
2. 新增受限的实时数据读取工具，测试文档与数值的跨源计算、空结果、过期结果、无权限和超时。用固定测试账本，避免查询真实业务库。
3. 给多轮追问增加事实、原文出处与失效条件。做十轮追问、变更文档、撤销权限和长输入压力测试。压缩后找不到原文就重新读取或说明证据缺口。
4. 用未参与调试的新题验收，提交每题轨迹、失败清单和成本报告，解释哪些请求继续用单次检索，哪些才需要有界 Agent。
