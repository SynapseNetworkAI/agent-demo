# RAG 链路设计

[手写入口](../README.md) · [学习路线](learning-plan.md) · [跨项目边界](../../agent-harness/docs/architecture.md)

教学集检查、文档加载、固定窗口和章节窗口已有可运行入口。[生产级解析与切分](production-ingestion.md)提供独立的框架对照实验。以下流程包含目标设计，向量建库、检索与问答等手写进度以 [README](../README.md) 和源码中的 `NotImplementedError` 为准。

## 1. 资料入库

第一步见 [DocumentLoader 手写教程](document-loader.md)。从清单中的一条 `Source` 出发，先确认字符、换行和来源信息，再把 `Document` 交给切分器。

```mermaid
flowchart TD
    A["文档清单 sources.csv"] --> B["DocumentLoader 读取 Markdown / TXT"]
    B --> C["Document 清洗正文和来源元数据"]
    C --> D{"切片策略"}
    D --> E["FixedWindow 固定窗口"]
    D --> F["SectionWindow 章节内再分窗"]
    E --> G["Chunk 版本 权限 章节 字符位置"]
    F --> G
    G --> R["渲染检索文本，原文和位置保持不变"]
    R --> H["复核实际 Token 后批量向量编码"]
    R --> I["关键词索引"]
    H --> J["按 chunk_id 对齐向量与原文"]
    I --> K{"索引版本和权限一致？"}
    J --> K
    K -->|通过| L["原子切换可读快照"]
    K -->|失败| M["保留原快照并报告失败"]
    N["questions.csv 含标准答案"] -.-> O["只进入评测器"]
```

`Source` 记录资料出处、租户、可读组、更新时间与版本。`Document` 保存统一换行后的文本。`Chunk` 通过 `[start,end)` 回到该版本的清洗正文。索引只负责选候选，原文与来源必须能根据标识取回。清洗会改变偏移，若要高亮原始 PDF，另存页码和布局映射。

**手算一次切片**　文本 `0123456789`，长度 5、重叠 2。起点每次前进 3，依次得到 `[0,5)`、`[3,8)`、`[6,10)`。第三片已经覆盖末尾，继续切会多出一片重复的 `9`。详见 [FixedWindow 手写教程](fixed-window.md) 中的停止条件、重叠开销和证据区间评测。

**索引演进**　先用 [MemoryIndex.visible 和 DenseRetriever.search](memory-index-dense-retriever.md) 确定可读范围并全量评分。后续保持上层 `Retriever.search` 和 `Hits` 不变，按[全量、IVF 与 HNSW 的对照实验](vector-index.md)决定是否引入独立向量搜索接口。单独存索引构建清单，包括语料版本、切片参数、向量空间、预处理策略、构建时间、成功和失败数。应用私有数据放在 `agent-rag/data/`，该目录已忽略。第一版无需另开数据库服务。

### 生产级资料接入

当资料扩展到 PDF、扫描件和表格时，在 `IndexBuilder` 内部增加可替换的解析与结构切分步骤。现有 `DocumentLoader` 专注 Markdown / TXT，二进制文件按格式直接交给对应解析器。先在独立样本上验证 [Docling、MinerU 等候选](production-ingestion.md#框架选型)。[Docling 的混合切分](https://docling-project.github.io/docling/concepts/chunking/)可作为结构与 Token 预算配合的参考实现。

```mermaid
flowchart TD
    A["IndexBuilder 接收可信 Source"] --> B{"按格式选择解析器"}
    B -->|Markdown 或 TXT| C["复用 DocumentLoader 与章节规则"]
    B -->|复杂文件| D["解析适配器恢复版面、表格与阅读顺序"]
    C --> E["ParsedDocument 标准正文与有序块"]
    D --> E
    E --> F["Chunker 选择章节、表格行组或混合策略"]
    F --> G["IndexEntry 原片、来源块、父节与检索文本"]
    G --> H{"定位、权限与最终 Token 合法？"}
    H -->|否| X["记录失败，停止本次发布"]
    H -->|是| I["编码、词法索引与原文映射写入同一候选快照"]
    I --> J{"片号、向量、版本与来源全部对齐？"}
    J -->|否| X
    J -->|是| K["一次切换可读快照"]
```

| 设计约束 | 交给哪一层保证 |
| --- | --- |
| 保留可引用的原文 | `ParsedDocument` 复用 `Document`，另存标题路径与块位置。跨页表保留多个页号和区域 |
| 检索增强与引用分开 | `IndexEntry.embedding_text` 可补章节、单位和列名。`Chunk.text` 始终能从标准正文还原 |
| 旧窗口继续可测 | 新适配器可对 `parsed.document` 调用原 `Splitter.split`。新增 `Chunker` 才需要理解结构块 |
| 只发布校验完整的快照 | 将解析器、OCR、模板、分词器和切分参数版本写入清单。`IndexWriter` 未来要连同父子关系和位置映射一起发布 |

这些类型是[接口草案](production-ingestion.md#如何接入-agent-rag)。目前 [索引接口](../src/agent_rag/ingestion.py) 接收切片与向量。[教学清单校验](../src/agent_rag/lab.py) 会按 UTF-8 读取标注对应的章节。接入 PDF 时要将离线标注校验改为核对已解析块或原页，不能把 PDF 路径直接写进现有文本清单就开始建库。

## 2. 固定两步问答

```mermaid
sequenceDiagram
    participant U as 用户
    participant R as TwoStepRag
    participant S as Retriever
    participant A as GroundedAnswerer
    participant H as TextModel
    participant M as UsageSink
    U->>R: 原问题 + 可信身份 + 快照
    R->>S: search(query, k)
    S->>S: 先权限过滤，再打分排序
    S-->>R: Hits
    alt 无授权证据
        R-->>U: INSUFFICIENT，无引用
    else 有候选
        R->>A: 原问题 + 可用证据 + 调用编号
        A->>A: 复核权限、去重、按预算选择证据
        A->>H: 独立指令 + 问题与证据
        H-->>A: Completion
        opt 收到可归属的用量
            A->>M: 核对 invocation_id 并记账
        end
        A->>A: 校验引用范围、答案和证据关系
        A-->>R: Answer 或证据不足
        R-->>U: 结论和可回查来源
    end
```

**以 q01 为例**　用户问“两个 Worker 看到了相同候选，谁可以执行？” 检索 `worker#候选与领取`。模型只拿到该段及必要上下文，回答“通过 claim 取得租约的 Worker”。程序将模型引用的片段编号映射到 [worker.md](../examples/corpus/worker.md) 的第一节。若只能找到“结束步骤”，虽然词语接近，也不能据此判断由谁领取。

**装配入口**　[build_two_step](../src/agent_rag/bootstrap.py) 已串起模型、计量与检索器。你需要在启动时读取 [Settings](../src/agent_rag/lab.py)，构建索引和检索器。由应用选择 `HarnessRegistry.text(profile)`，传给 `GroundedAnswerer`，再把检索器、回答器和 `top_k` 注入 `TwoStepRag`。请求到达时从身份系统生成 `Scope`，固定快照并创建 `Query`。分配 `Invocation` 只生成关联编号，收到调用证据才记录实际用量。[build_runtime](../src/agent_rag/runtime.py) 已把 `rag_readonly` 绑定到公共文本客户端。`runtime.two_step(retriever)` 负责上述装配，`GroundedAnswerer.generate` 负责发出一次请求。`answer` 和 `ask` 的检索、拒答与引用逻辑保留为练习。

```mermaid
flowchart LR
    Q["一个问题 trace_id"] --> R["应用固定访问范围和快照"]
    R --> F["手写检索与证据筛选"]
    F -->|无证据| N["拒答，不调用模型"]
    F -->|有证据| G["为本次生成分配 invocation_id"]
    G --> T["公共 TextModel 只提交授权文本"]
    T -->|正常返回| V["手写引用校验"]
    T -->|成功或中断且有用量| B["公共计量和版本化估价"]
    B --> D["RAG data/usage"]
    T -->|技术失败| X["向上传播并保留原始失败类别"]
```

只测试生成链路可以单独使用 `generate`。该命令不会执行图中的检索和引用校验。

| 参数 | 初始值 | 影响 |
| --- | ---: | --- |
| `size / overlap` | 240 / 40 | 按字符切片。接入模型前另做 Token 预算检查 |
| `candidates` | 10 | 每路初选数量，只有 4 条合规候选时直接取 4 条 |
| `top_k` | 3 | 最多交给回答阶段的片段数，仍需检查输入预算 |
| `rrf_k` | 60 | 融合名次的平滑常数，与返回片段数分开 |
| `max_searches` | 2 | 单次提问最多执行的只读搜索次数 |
| `timeout_ms` | 15000 | 整次 Agentic 请求的时间上限，每次调用沿用剩余时间 |

### 三种检索如何比较

向量检索先读 [编码与余弦相似度](embedding-cosine.md)。文档和问题使用同一对编码规则，共享 `space_id`。若只改变标题拼接方式，也需要按新模板重建文档向量并区分快照。原始 `Chunk.text` 和位置保持不变，参见 [标题对照实验](labs/embedding-evaluation.md)。

1. Dense 基线。余弦相似度为点积除以两向量模长的乘积。查询与文档必须在同一向量空间。`(1,0)` 与 `(1,1)` 的相似度约为 0.707。
2. 混合检索。关键词路抓精确标识，向量路抓改写。两路先按同一授权范围过滤，再分别排序。对同一片累加 `1 / (rrf_k + rank)`，每路名次从 1 开始。A 只在第一路排第 1 时得 `1/61`。B 分别排第 2 和第 1 时得 `1/62 + 1/61`，会排在 A 前。
3. 重排。只对已召回的授权候选按问题与片段的匹配程度重新排序。最终返回 `top_k`。重排不能补回从未召回的段落。

### 从子片回到完整证据

第一版 `Hit` 已带正文。若后续采用[父子检索](production-ingestion.md#小片召回与父节回读)，先在同一检索器内实验按需扩展，保持 `Search` / `Finish` 协议不变。参照 [Bedrock 的层级切分](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-chunking.html)，子片用于定位，父节补充条件。合并相同父节后，按当前权限、固定快照和生成预算取回必要范围。整节回读不能跳过授权检查。

例如命中投影仪一行后还要读表头和讲师例外。记录“命中哪些子片、回读哪些区间、最终发送哪些证据、答案引用了谁”。以后把目录和阅读拆成独立动作时，再扩展动作类型、只读工具列表、超时与调用次数，并重跑同一组问题。

## 3. 有界 Agentic RAG

```mermaid
flowchart TD
    A["Query 固定权限和快照"] --> B{"还有时间和搜索次数？"}
    B -->|有| C["Planner.decide 分配独立调用编号"]
    C --> D{"动作是否受支持？"}
    D -->|Search| E{"与以前的查询重复？"}
    E -->|否| F["只变更查询文本，执行授权检索"]
    F --> G["记录 Observation，次数加一"]
    G --> B
    E -->|是| H["合并授权证据并去重"]
    D -->|Finish| H
    D -->|未知动作| X["中止并记录协议错误"]
    B -->|次数耗尽| H
    B -->|超时| T["TimeoutError"]
    H --> I{"有证据且仍在期限内？"}
    I -->|有| J["同一个 Answerer 生成与核验"]
    I -->|无证据| K["拒答"]
    I -->|超时| T
```

**q15 的预期轨迹**　搜索“租约到期能否再次运行”得到 `lease#重放风险`，仍缺记录去重规则。下一次搜索“重放结果的 invocation_id”得到 `sessions#执行编号`。最多搜索两次，随后交给同一个回答器核实两条引用。若第二轮没有补齐证据，应该明确回答范围或拒答。这是预期路径，实际得分留给评测。

| 区别 | 固定两步 | 有界循环 |
| --- | --- | --- |
| 检索决策 | 应用调用一次 | 模型返回 `Search` 或 `Finish` |
| 工具权限 | 应用只读查索引 | 同一检索器，动作里没有可改权限的字段 |
| 费用 | 查询编码、可选重排、至多一次生成 | 还要累计每轮规划、额外检索和最终生成 |
| 适合验证 | 简单事实与基准质量 | 跨文档、首轮缺证据、问题拆解 |

[RagRuntime.agentic](../src/agent_rag/runtime.py) 接收自己的检索器与规划器，复用固定流程的回答器。`AgenticRag.new_call` 为每次规划或回答分配独立编号，并限制可用毫秒数。在 `Planner.decide` 中使用 `runtime.generate_for(call, instruction=..., content=...)` 沿用该编号，不能在同一次决策中再分配新号。循环与决策解析留给练习 08。

RAG 自己控制循环时用无工具的 `TextModel` 实现规划器。若以后改用会话型 SDK 托管循环，必须能限制为只读检索工具、限制请求次数和时间，并将每次检索交回 RAG 做授权。不能满足约束就不用该适配器。只选择一层负责循环。

## 4. 评测和定位

[单元验收表](evaluation-guide.md#把各个单元分开验收)给出输入与期望，[q15](evaluation-guide.md#用-q15-手算一次)演示如何还原两次搜索。参考 ApeMind [切分边界](https://apemind.ai/docs/guide/chunk-boundaries.html)、[问答集评测](https://apemind.ai/docs/guide/datasets.html) 和 [第 5 讲的引用验证](https://apemind.ai/docs/course/05-verifiable-citations.html)，建议在评测侧保留下列观察点。它们是后续实验设计，现有计量回执只覆盖模型调用。

| 观察点 | 建议记录的最小信息 | 单独验证 |
| --- | --- | --- |
| 文档解析 | 文件和解析器版本、页号、块类型、表格行列、OCR 状态 | 阅读顺序与金额正确，原始位置可核对 |
| 切分发布 | 快照、片号、原文区间、父节、检索模板、实际 Token 与向量空间 | 片段可还原，增强不超长，失败不发布 |
| 每次查询 | trace、轮次、权限范围摘要、各路候选及排序、执行状态 | 标准节在哪一步消失，工具有无超时或截断 |
| 组装证据 | 实际读入和发送的片号、丢弃理由、长度 | 搜到的原文能否完整进入生成请求 |
| 作答与引用 | 决策及回答调用号、停止原因、引用片号、费用完整度 | 每条结论是否可核对，是否超预算 |
| 离线评分 | 题集版本、题号、预期来源、评分版本、人工改判理由 | 相同题目逐项对比，金标准只进入离线评测 |

当前 `Hit` 已带原文，暂时直接检查最终发送集合。引入目录摘要后，单独为读取正文登记成功事件。目录预览、正文、发送给模型的片段三者不得混算。保留可追溯标识即可，生产日志不能直接记录私有原文。

```mermaid
flowchart LR
    Q["固定题集 + 快照"] --> B["运行基线和变体"]
    B --> R["保存排名、引用、耗时和用量"]
    R --> K["对照标准章节算 Recall 和倒数排名"]
    R --> A["核验回答、忠实度和拒答"]
    R --> P["比较 P95 与每题费用"]
    K --> D["按题号复盘差异"]
    A --> D
    P --> D
    D --> F["补回归题，每次只改一个因素"]
    F --> B
```

- 对可回答题，`Recall@K = 前 K 片覆盖的不同标准章节数 / 标准章节总数`。q15 只命中一节得 0.5。若第一条正确证据排第 2，倒数排名为 0.5。前 K 都没命中为 0，按题平均得到 MRR@K。
- 拒答正确率看应拒答题中正确拒答的比例。另报可回答题误拒率、执行异常数和越权数。q14/q16 不能复用仅按问题文本生成的缓存键。
- 引用检查分两层。`valid_citations` 只校验编号，人工再按事实核对原文是否支持结论。检索对、回答错时检查输入裁剪和提示词。检索错时先查版本、切片、授权、名次。
- 用量采集和计价分别统计完整度。缺用量、缺价目、确定零请求是三种情形。只比较口径相同的费用，标明嵌入、重排成本是否已计入。
- 跨切分策略时，固定窗口的 `section` 可能为空。用冻结正文的证据区间评测单片完整率和回读后覆盖率，跨解析器改用原页或单元格对齐。详见[分层评测与发布](production-ingestion.md#分层评测与发布)。

## 上线前检查

| 注入的变化 | 预期与排查点 |
| --- | --- |
| q14 之后立刻问 q16 | 普通组不能看到演练标记、私有引用或缓存。检查租户、权限版本、快照和两路召回 |
| 修改文档再撤权 | 发布新索引前也要按最新授权拒绝访问，失效缓存，检查引用详情和重排输入 |
| 新快照构建中断 | 读者仍使用完整旧快照，失效文档由撤权或删除标志拦截 |
| 表格跨片、例外在邻段 | 逐层核对表头、单位、行与例外。正文正确但模型未读到时，回查组装和预算 |
| 命中后父节被撤权 | 父节回读、引用详情与缓存不得返回正文。核对当前授权和已固定的文档版本 |
| 模型输入含文档内命令 | 文档只作资料，生成器不能执行命令或改变作用域 |
| 模型断连或计量写入异常 | 分类记录技术故障，已产生用量可独立补记，禁止为补价重复调用 |
| 规划器不断改写同一问题 | 按次数、重复检查与整次时限停止，确认每次调用有独立编号 |
| 再次导入同一文档 | 相同输入与参数生成稳定编号，重复导入不增加逻辑切片数 |
