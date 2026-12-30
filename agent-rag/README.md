# agent-rag · 从文档检索到 Agentic RAG

用自己的 Agent 项目练习知识库问答。先完成一个能定位原文、能拒答的两步 RAG，再让模型在有限次数内决定是否继续检索。学习路线按每周 6～8 小时安排。

[八周学习计划与资料](docs/learning-plan.md) · [架构与数据流](docs/architecture.md) · [实验记录模板](docs/experiment.md) · [公共 Harness 设计](../agent-harness/docs/architecture.md) · [仓库首页](../README.md)

## Agentic RAG 学习入口

| 想学什么 | 从哪里开始 | 做完应能解释什么 |
| --- | --- | --- |
| 完整开发顺序 | [四阶段八讲实战笔记](docs/apemind-course.md) · [八周对照表](docs/learning-plan.md#八讲与八周如何配合) | 什么时候从单次检索升级到自主补查 |
| 切分是否合理 | [手写 FixedWindow](docs/fixed-window.md) · [七组参数对照](docs/fixed-window.md#离线评测实验) · [独立样本](docs/labs/boundary-policy.md) | 哪些情况下重叠能保住证据，哪些情况下只有开销增加 |
| 生产资料如何入库 | [解析与切分方案](docs/production-ingestion.md) · [框架选型](docs/production-ingestion.md#框架选型) · [三个本地实验](docs/production-ingestion.md#用同一份资料复现实验) | 如何定位错列、切片缺条件和父节回读失败，哪些环节值得自己写 |
| Transformer 如何计算注意力 | [中文研读译本](docs/Transformer-2017-1706.03762v7-zh-CN.pdf) · [英文原版](docs/Transformer-2017-1706.03762v7-en.pdf) · [手算 Q、K、V](docs/labs/qkv-attention.md) · [Python 实验](examples/qkv_attention.py) | 为什么“银行”和“步行”的“行”在第一层有相同的查询，却得到不同的输出 |
| BERT 怎样学到上下文 | [中文研读译本](docs/BERT-2018-1810.04805v2-zh-CN.pdf) · [英文原版](docs/BERT-2018-1810.04805v2-en.pdf) | 为什么同一个“行”会产生不同的向量，直接取 BERT 的 `[CLS]` 做检索有什么局限 |
| 向量如何表示语义 | [手写 Embedder.encode 与 cosine](docs/embedding-cosine.md) · [标题对照实验](docs/labs/embedding-evaluation.md) · [60 条检索记录](docs/labs/embedding-lab-v1.csv) | 同一个字如何随上下文变化，为什么高分仍可能答错 |
| 每次要比较多少向量 | [手写 MemoryIndex 与 DenseRetriever](docs/memory-index-dense-retriever.md) · [全量检索、IVF、HNSW 与评测](docs/vector-index.md) | 为什么权限要先过滤，k 控制什么，近似搜索漏掉了哪些切片 |
| 如何从问题得到有依据的回答 | [青禾银行问答全流程](docs/qinghe-bank-rag.md) · [可调试的 Python 示例](docs/labs/qinghe_bank_rag.py) | 答案中的 9 点来自哪里，为什么周日问题检索到高分原文仍要拒答 |
| 每个单元怎么测 | [单元验收表](docs/evaluation-guide.md#把各个单元分开验收) · [q15 手算与排障](docs/evaluation-guide.md#用-q15-手算一次) | 怎样区分没搜到、没读到、没用对和引用错误 |
| 多查两次是否值得 | [中文研读 PDF](docs/ApeMind-Retriever-vs-Tool-Budget-zh-CN.pdf) · [Markdown](docs/ApeMind-Retriever-vs-Tool-Budget-zh-CN.md) · [实验记录](docs/experiment.md) | 如何使用相同问题比较质量、时延、费用与退步题 |

课程示例、论文实验和仓库的 20 题各自独立。仓库练习最终要交付能定位原文、按权限补查、核验引用、缺证据时拒答的问答系统，以及可复查的逐题报告。

## 现在能跑什么

已提供配置、数据清单、权限标签、20 道带证据的教学题、文档加载、固定窗口与章节切分、本地 BGE 向量编码、余弦相似度、校验入口、公共 SDK 的文本生成入口和费用记录。青禾银行示例独立演示问答流程。通用索引、检索、证据组装、引用校验、评测和 Agent 决策仍留给你手写。`check` 和默认回归都可离线运行。

从仓库根目录 `agent-demo` 执行。准备、启动、测试和 PyCharm 统一使用根目录的 `.venv/bin/python`。下面的命令用 Python 3.12 同步依赖，包括 PyTorch 和 Transformers 5。普通回归无需下载 BGE 权重。

```bash
# 第一次用 uv 准备最小环境时执行。--inexact 保留工作区已安装的其他依赖。
uv sync --locked --package agent-rag --no-dev --inexact --python 3.12
./agent-rag/infra/start.sh check
./agent-rag/infra/test.sh
```

预期输出为 `清单校验通过 | lab-v1 | 5 篇 | 20 题 | 5 道应拒答`。资料在 [sources.csv](examples/sources.csv)，题目和人工标注在 [questions.csv](examples/questions.csv)。其中值班手册为虚构演练数据，整套样本供学习使用，不代表生产系统的真实问答质量。

## 第一小时

从 [练习 01 · 手写 DocumentLoader 文档加载器](docs/document-loader.md) 开始。跟着一篇真实文档看清输入和返回值，动手验证 UTF-8 BOM 与换行处理，再对照中文注释、单元测试和 PyCharm 调试步骤。

1. 读 [worker.md](examples/corpus/worker.md)，手工回答 q01。写下是哪一节支持你的答案。
2. 运行下方第一条命令。若看到 `NotImplementedError: 01 读取与清洗`，说明已经进入练习。打开 [ingestion.py](src/agent_rag/ingestion.py)，只实现 `DocumentLoader.load`。
3. 在 [__main__.py](src/agent_rag/__main__.py) 的 `DocumentLoader().load(...)` 行打断点。PyCharm 使用模块名 `agent_rag`、参数 `load`、工作目录 `agent-rag`。单步观察 `Source → Document`，确认来源没有丢失。
4. 重跑两条命令。两项测试通过，入口能打印首篇文档编号、标题与字符数，就可以开始切片。

```bash
./agent-rag/infra/test.sh tests.ingestion_lab.LoaderTests
./agent-rag/infra/start.sh load
```

## 手写顺序

| 阶段 | 文件和方法 | 验收入口，接在 `./agent-rag/infra/test.sh` 后面 |
| --- | --- | --- |
| 01 | [DocumentLoader.load](docs/document-loader.md) | `tests.ingestion_lab.LoaderTests` |
| 02 | [FixedWindow.split](docs/fixed-window.md) · [源码](src/agent_rag/ingestion.py) | `tests.ingestion_lab.ChunkTests.test_offsets` 与 `tests.ingestion_lab.ChunkTests.test_reject_stalled_window` |
| 02B | [SectionWindow.split](src/agent_rag/ingestion.py) | `tests.ingestion_lab.ChunkTests.test_section_uses_document_offsets` |
| 03A | [Embedding 与余弦相似度](docs/embedding-cosine.md) · [BGE 骨架](src/agent_rag/embeddings.py) · [编码接口](src/agent_rag/ingestion.py) | `tests.retrieval_lab.RetrievalTests.test_cosine`。真实模型实验见[分步测试](docs/embedding-cosine.md#测试和验收) |
| 03B | [MemoryIndex.visible 授权候选](docs/memory-index-dense-retriever.md) · [源码](src/agent_rag/retrieval.py) | `tests.retrieval_lab.MemoryIndexTests` |
| 03C | [DenseRetriever.search 全量检索](docs/memory-index-dense-retriever.md#按阶段运行测试) · [测试](tests/retrieval_lab.py) | `tests.retrieval_lab.DenseRetrieverTests` 与 `tests.retrieval_lab.RetrievalTests.test_authorize_before_top_k` |
| 03D | [离线建库](src/agent_rag/ingestion.py) · `IndexBuilder.build` | `tests.ingestion_lab.IndexTests` |
| 04 | [固定两步](src/agent_rag/pipeline.py) · `GroundedAnswerer.answer`、`TwoStepRag.ask` | `tests.pipeline_lab.PipelineTests.test_empty_evidence_skips_generation` 与 `tests.pipeline_lab.PipelineTests.test_pass_authorized_evidence` |
| 05 | [关键词与融合](src/agent_rag/retrieval.py) · `KeywordRetriever`、`reciprocal_rank_fusion`、`HybridRetriever` | `tests.retrieval_lab.RetrievalTests.test_rrf` |
| 06 | [评测](src/agent_rag/evaluation.py) · `retrieval_score`、`valid_citations` | `tests.pipeline_lab.PipelineTests.test_scores` 与 `tests.pipeline_lab.PipelineTests.test_unknown_citation` |
| 07 | 更新索引、撤权、缓存和审计 | 依照[上线前检查](docs/architecture.md#上线前检查)补集成测试 |
| 08 | [有界 Agent](src/agent_rag/agentic.py) · `Planner.decide`、`AgenticRag.ask` | `tests.pipeline_lab.PipelineTests.test_bounded_agent` |

默认测试只检查框架。下方命令显式运行手写练习的行为测试，尚未实现的方法会抛出 `NotImplementedError`。这些测试覆盖关键边界，真实模型、索引发布与端到端质量仍需按学习计划验证。

```bash
./agent-rag/infra/test.sh tests.ingestion_lab tests.retrieval_lab tests.pipeline_lab
```

## 本地 BGE 手写练习

[准备脚本](infra/setup_bge.sh)按 [uv.lock](../uv.lock) 同步根目录 `.venv`，再检查[智源 BGE 中文模型](https://huggingface.co/BAAI/bge-small-zh-v1.5)的本地文件，已有完整权重时跳过下载。[配置](config/application.toml)中 `[embedding].model_dir` 相对于 `agent-rag` 解析，`batch_size` 控制每批文本条数。模型推理无需生成模型密钥，详见[模型与解释器](docs/embedding-cosine.md#准备本地模型与解释器)。

```bash
./agent-rag/infra/setup_bge.sh
./agent-rag/infra/test.sh tests.test_embedding_config
# 现在可以先验证初始化和真实推理。两个模拟测试和一个离线模型测试应全部通过。
HF_HUB_OFFLINE=1 ./agent-rag/infra/test.sh \
    tests.embedding_lab.BgeInitTests tests.embedding_lab.BgeTests.test_local_model
# 运行编码练习，再用本地模型查看青禾银行的注意力、检索排名和证据。
HF_HUB_OFFLINE=1 ./agent-rag/infra/test.sh tests.embedding_lab
.venv/bin/python agent-rag/docs/labs/qinghe_bank_rag.py --attention
```

## 两个应用如何使用 Harness

Workflow 处理任务与交付，RAG 管理证据和访问控制。两边共享 [agent-harness](../agent-harness/README.md) 的计量、路由和调用契约。[build_two_step](src/agent_rag/bootstrap.py) 把模型、检索器与计量出口装配到同一个问答对象。RAG 依赖文本生成接口，向量编码和重排单独装配。`rag_readonly` 已在[配置](config/application.toml)中绑定兼容 Chat Completions 的模型。通过 [build_runtime](src/agent_rag/runtime.py) 读取模型与价格，`runtime.two_step(retriever)` 传入手写检索器。`runtime.agentic(retriever, planner)` 装配有搜索次数和时限的循环。每个问题创建一个运行时，每次改写、规划、回答分别申请一个 `invocation_id`。

## 单独验证模型连接

先通过当前终端的环境变量提供 `DEEPSEEK_API_KEY`。以下命令不读取题库或示例文档。

```bash
# 仅请求模型列表，核对服务和配置名
./agent-rag/infra/start.sh check-model

# 可选。发送一次真实生成请求，会产生费用，只传入允许发送的文字
./agent-rag/infra/start.sh generate --prompt "用一句话解释检索召回率"
```

`generate` 用于联调文本接口，不执行检索。输出包含模型名和 `trace_id`。收到可归属的用量后，在 `agent-rag/data/usage/<invocation_id>.json` 记录模型、Token、价格版本和费用，不保存问题、答案和密钥。没有回执时不能按零费用处理。测试见 [test_runtime.py](tests/test_runtime.py)。

## 论文与引用出处

- Ashish Vaswani 等，[Attention Is All You Need](https://arxiv.org/abs/1706.03762v7)，发表于 [NIPS 2017](https://papers.nips.cc/paper_files/paper/2017/file/3f5ee243547dee91fbd053c1c4a845aa-Paper.pdf)。本地[英文原版](docs/Transformer-2017-1706.03762v7-en.pdf)保留 arXiv v7 全文。[中文研读译本](docs/Transformer-2017-1706.03762v7-zh-CN.pdf)为非官方译编，合并了部分段落。图 1～5 和表 1～4 依据原文首页 Google 的学术使用说明署名收录，表格用中文重排。第 11 页标注了英译法成绩在不同版本中的差异，第 17～18 页补充了手算和本地 BGE 实验。
- Jacob Devlin、Ming-Wei Chang、Kenton Lee、Kristina Toutanova，[BERT 原论文](https://arxiv.org/abs/1810.04805v2)，2018 年首发，2019 年修订并发表于 [NAACL-HLT 2019](https://aclanthology.org/N19-1423/)。本地 [英文原版](docs/BERT-2018-1810.04805v2-en.pdf) 保留 arXiv v2。[中文研读译本](docs/BERT-2018-1810.04805v2-zh-CN.pdf) 为非官方译编，合并了部分段落与脚注。原图、表格和参考文献取自会议版，表格已用中文重排，详见 [ACL 许可说明](https://aclanthology.org/faq/copyright/) 与 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。第 18 页为本项目的 BGE 检索实验补充。
- 生产级解析实验对照 [Docling 混合切分](https://docling-project.github.io/docling/concepts/chunking/)和 [LangChain 递归切分](https://docs.langchain.com/oss/python/integrations/splitters/recursive_text_splitter)。框架比较、原始样本、版本和实测条件见[解析与切分方案](docs/production-ingestion.md)。
- 向量编码练习使用智源研究院 [BAAI/bge-small-zh-v1.5 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) 和 [C-Pack 论文](https://arxiv.org/abs/2309.07597)，余弦定义见 [scikit-learn 文档](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.pairwise.cosine_similarity.html)。[标题对照结果](docs/labs/embedding-evaluation.md) 来自本仓库教学语料的本地检索实验。
- Patrick Lewis 等，[Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks](https://arxiv.org/abs/2005.11401v4)。本地 [英文原版](docs/RAG-2020-2005.11401v4-en.pdf) 与 [中文学习版](docs/RAG-2020-2005.11401v4-zh-CN.pdf) 用于理解检索和生成如何结合。
- Guanghui Yu、Qingyuan Dai，[What the Budget Buys](https://apemind.ai/papers/apemind-retriever-vs-tool-budget.pdf)，ApeMind 技术报告。[作者中文解读](https://apemind.ai/research/retriever-vs-tool-budget/zh) 与本仓库的 [中文研读版](docs/ApeMind-Retriever-vs-Tool-Budget-zh-CN.md) 分开标示。报告数字来自原文，项目实验需自行运行。
- ApeMind [实战课原始目录](https://apemind.ai/docs/course/index.html)、[看解析结果，调整切分](https://apemind.ai/docs/guide/chunk-boundaries.html)、[用问答集验收](https://apemind.ai/docs/guide/datasets.html)。逐讲原文链接见 [八讲笔记](docs/apemind-course.md)，其他扩展阅读的来源见 [学习计划](docs/learning-plan.md)。
