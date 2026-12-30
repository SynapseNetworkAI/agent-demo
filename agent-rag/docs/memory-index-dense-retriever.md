# 练习 03B～03C · 从可读切片到向量排名

[八周计划](learning-plan.md) · [青禾银行实验](qinghe-bank-rag.md) · [全量检索、IVF 和 HNSW](vector-index.md) · [源码](../src/agent_rag/retrieval.py) · [测试](../tests/retrieval_lab.py)

先回答一个问题。库里有四个切片，两个满分切片都无权查看。用户要第一名，应该返回空，还是返回可读切片里分数最高的一个？

**应该返回可读范围内的第一名。** 如果先取全库第一名再删掉越权结果，用户就会拿到空结果。接下来的两个方法把“能读哪些”和“最像哪条”分开处理。本页只给出数据、推导、断点和验收条件，两个方法体留给你写。

## 从哪里开始执行

暂时不依赖建库命令和大模型。打开 [retrieval_lab.py](../tests/retrieval_lab.py)，从 `MemoryIndexTests.test_public_keeps_pairs_in_source_order` 启动 Debug。等 03B 通过，再从 `DenseRetrieverTests.test_one_query_encoding_and_exact_scores` 进入 03C。

```mermaid
flowchart TD
    Test["今天的入口 · 测试准备四行数据"] --> R["DenseRetriever.search"]
    Ask["后续入口 · TwoStepRag.ask"] -.-> R
    R --> Guard{"k、快照和向量空间有效吗？"}
    Guard -->|否| Fail["抛出 ValueError"]
    Guard -->|是| V["MemoryIndex.visible 取当前身份的可读行"]
    V --> Any{"有可读行吗？"}
    Any -->|否| Empty["返回空元组，跳过编码"]
    Any -->|是| Encode["原始问题只编码一次，使用查询模式"]
    Encode --> Count{"返回恰好一个向量吗？"}
    Count -->|否| Fail
    Count -->|是| Score["对所有可读行调用 cosine，保留切片和得分"]
    Score -->|坏向量| Fail
    Score --> Sort["分数降序，同分按 chunk_id 升序"]
    Sort --> Top["最多返回 k 个 Hit，组成元组"]
    Top -.-> Answer["后续 · GroundedAnswerer 核验证据与引用"]
```

虚线表示后续练习。今天用测试直接构造内存索引，先把中间这段走通。以后 `IndexBuilder.build` 负责建库，问答时只读已经发布的索引。

## 先认识对象

字段定义见 [models.py](../src/agent_rag/models.py) 和 [Embedder 协议](../src/agent_rag/ingestion.py)。

| 对象或字段 | 示例 | 使用时要回答的问题 |
| --- | --- | --- |
| `MemoryIndex.snapshot` | `v1` | 这一整份索引对应哪次语料发布？ |
| `MemoryIndex.space_id` | `space` | 建库用的向量与这次问题的向量能否直接比较？ |
| `MemoryIndex.rows` | 外层是多行，内层是 `(Chunk, Vector)` | 取到向量后，如何知道对应哪段原文？ |
| `Chunk.source` | `tenant=lab`，`group=public` | 当前用户有权读这段原文吗？ |
| `Query.scope` | 租户 `lab`，可读组集合含 `public` | 本次请求代表谁？权限由可信身份信息提供。 |
| `Query.text` | 谁可以领取任务？ | 这次唯一需要编码的文本是什么？ |
| `Hit` 与 `Hits` | 单条包含切片和分数，外层是元组 | 交给回答器的原文、来源和顺序是什么？ |

注意两个版本号的区别。`Source.version` 表示单篇资料的版本，`Query.snapshot` 约束整次检索使用的一批资料。建库和查询的向量空间也必须一致。两个编码器都输出 512 维，仍可能因为训练权重或池化方式不同而无法比较。

## 03B 先写 MemoryIndex.visible

**编辑位置**　[MemoryIndex.visible](../src/agent_rag/retrieval.py#L59)。数据来自 [测试文件的 ROWS](../tests/retrieval_lab.py#L25)。先用笔圈出当前请求可读的整行，不需要计算任何分数。

| 行号从 0 开始 | chunk_id | 租户 | 可读组 | 文档向量 | lab 的 public 用户 |
| ---: | --- | --- | --- | --- | --- |
| 0 | ops | lab | ops | (1, 0) | 同租户，缺少组权限 |
| 1 | b | lab | public | (3, 4) | 可读 |
| 2 | other | another | public | (1, 0) | 同组，租户不同 |
| 3 | a | lab | public | (4, 3) | 可读 |

```mermaid
flowchart TD
    Start["读取共享快照，准备本次请求的结果"] --> More{"还有下一行？"}
    More -->|有| Row["取出这一行的切片和向量"]
    Row --> Tenant{"切片来源属于当前租户？"}
    Tenant -->|否| More
    Tenant -->|是| Group{"当前身份拥有来源要求的组？"}
    Group -->|否| More
    Group -->|是| Keep["保留整行，维持原始顺序"]
    Keep --> More
    More -->|没有| Return["返回元组，原索引保持不变"]
```

### 下笔前想清楚三个细节

1. **读取哪一层。** 每一行是二元组，租户和组都在第一个元素的 `source` 上。第二个元素是向量，本步无需读取其中任何分量。若只保留切片，下一步就得重新找对应的向量。
2. **什么时候继续。** 某行不满足条件，只能说明这一行不可见。对照上表，如果检查第 0 行后就返回，后面的 b 和 a 都会消失。
3. **什么时候结束。** 检查完所有行后形成一次请求自己的结果。不要删除共享快照中的私有行。先用公开身份，再用运维身份，再切回公开身份，三次结果应互相独立。

| 输入身份 | 预期可见的 chunk_id，按入库顺序 | 说明 |
| --- | --- | --- |
| lab，public | b、a | 此时还没有排序 |
| lab，public 和 ops | ops、b、a | 同一用户可以拥有多个组 |
| lab，只有 ops | ops | 测试故意只给一个组，不能擅自补 public |
| another，public | other | 相同组名不能跨租户使用 |
| lab，空组集合 | 空元组 | 无授权资料 |

**调试提示**　第一次循环展开记录中的 `source`，比较它的租户和组与 `scope`。最后一轮结束时，公开用户的临时结果应只有两行，原索引仍有四行。教学清单中的 ops 用户还拥有 public，是因为 [load_lab](../src/agent_rag/lab.py) 显式授予了这两个组。

## 03C 再写 DenseRetriever.search

**编辑位置**　[DenseRetriever.search](../src/agent_rag/retrieval.py#L84)。复用 03B 返回的可读记录和现有的 [cosine](../src/agent_rag/retrieval.py#L34)。要构造单条命中时，记得从 `.models` 导入 `Hit`。`Hits` 只是结果元组的类型别名。

### 第一步　先排除不可能正确的请求

| 条件 | 预期行为 | 业务原因 |
| --- | --- | --- |
| k 为 0、负数、小数、布尔值 | 编码前抛 `ValueError` | 结果上限必须是正整数。Python 把 `True` 视作整数的子类 |
| 问题快照和索引快照不一致 | 编码前抛 `ValueError` | 避免把新资料的结论引用到旧版本 |
| 编码器和索引的 `space_id` 不同 | 即使索引为空也要抛 `ValueError` | 这是配置不一致，空结果会掩盖错误 |
| 请求有效、没有可见记录 | 返回空元组，跳过问题编码 | 无候选是一种正常的查询结果 |

### 第二步　确认问题只被编码一次

用 `query.scope` 请求索引给出候选。候选非空时，把问题原文作为一个只含一条文本的批次交给编码器，选择查询模式。文档已在建库阶段编码，BGE 自己添加查询指令。这里无需重新加载模型、拼接指令或把候选正文一起编码。

在断点里区分以下三种形状。

| 值 | 含义 |
| --- | --- |
| `("谁可以领取任务？",)` | 输入批次，末尾逗号表示单元素元组 |
| `((1.0, 0.0),)` | 测试编码器返回的一个批次，里面只有一个向量 |
| `(1.0, 0.0)` | 真正参与余弦计算的二维查询向量 |

测试使用固定向量，方便手算。只传了一条问题却返回零个或两个向量时，应报告数量错误。默认取第一条会掩盖编码器与上游协议不一致的问题。

### 第三步　先手算，再逐条核对

仍用公开用户、问题向量 (1, 0)。每行得分等于点积除以两个向量长度的乘积。

| 可读行 | 点积 | 文档向量长度 | 余弦得分 |
| --- | ---: | ---: | ---: |
| b，(3, 4) | 3 | 5 | 0.6 |
| a，(4, 3) | 4 | 5 | 0.8 |

问题向量长度为 1。两条私有或跨租户记录虽然方向完全相同，却不应进入 `cosine`。**k=1 时仍要比较两条可读记录**，如果打完第一条就停，会把 b 错当成第一名。

打分后保留原切片和原始浮点分数。若可见向量维度错误、为零或含非法数值，让已有校验报错。不要把异常吞成“没有搜索结果”。

### 第四步　确定排名后截断

- 分数高的在前。先按未取整的分数比较，日志里再保留小数。
- 分数相同，按 `chunk_id` 升序。测试故意先给 b=(10,0)，再给 a=(1,0)。两者与问题的余弦都是 1，第一名应为 a。若对整个排序键反向，可能把编号也反向。
- 最多保留 k 条，最终返回元组。k 大于可见数量时只返回真实命中，不重复补齐。零分或负分也可以入选，是否能回答留给下一阶段核验。

### 第五步　顺着断点检查一次完整调用

| 断点 | 观察到的内容 | 不符合时先查哪里 |
| --- | --- | --- |
| 进入 search | `snapshot=v1`，双方 `space_id=space` | 测试数据、快照和编码器装配 |
| visible 刚返回 | b、a | 检查过滤条件与循环结束位置 |
| 问题编码完成 | 一条二维向量 | 批次外层、原始问题、查询模式 |
| 两条资料都打完分 | b 约 0.6，a 约 0.8 | 是否拿错向量或漏掉归一化 |
| k=1 返回前 | 只有 a，分数约 0.8 | 是否提前截断、同分顺序是否正确 |

## 按阶段运行测试

从仓库根目录执行。三个命令都无需下载模型，也不调用生成接口。测试使用根目录的 `.venv` 和本地教学清单。

```bash
# 先完成 03B，5 个测试只依赖 MemoryIndex。
./agent-rag/infra/test.sh tests.retrieval_lab.MemoryIndexTests

# 再完成 03C，10 个测试复用真实的 visible 和 cosine，只有编码器是替身。
./agent-rag/infra/test.sh tests.retrieval_lab.DenseRetrieverTests

# 最后验证原有的授权与 Top-1 组合用例。
./agent-rag/infra/test.sh tests.retrieval_lab.RetrievalTests.test_authorize_before_top_k
```

想只调试一个分支，在测试类名后面加方法名。例如第一条用例验证整条链路，第二条专门统计打分次数。

```bash
./agent-rag/infra/test.sh tests.retrieval_lab.DenseRetrieverTests.test_one_query_encoding_and_exact_scores
./agent-rag/infra/test.sh tests.retrieval_lab.DenseRetrieverTests.test_k_one_still_scores_all_and_only_visible_rows
```

| 测试主题 | 对照用例 |
| --- | --- |
| 可见行配对、权限隔离 | `test_public_keeps_pairs_in_source_order`、`test_multiple_groups_do_not_cross_tenants` |
| 空组、空索引、身份切换 | `test_public_is_not_implicitly_granted`、`test_empty_or_unrelated_index`、`test_switching_identity_does_not_change_snapshot` |
| 问题编码与全量打分 | `test_one_query_encoding_and_exact_scores`、`test_k_one_still_scores_all_and_only_visible_rows` |
| 同分、k 大于候选数 | `test_ties_use_chunk_id_before_truncation`、`test_large_k_keeps_all_scores_without_padding` |
| 空范围、参数、快照、向量空间 | `test_no_visible_rows_skips_encoding`、`test_invalid_k_before_encoding`、`test_stale_snapshot_before_encoding`、`test_different_space_before_encoding` |
| 编码返回数量、损坏的向量 | `test_encoder_must_return_one_vector`、`test_corrupt_visible_vector_is_not_a_miss` |

两个方法最初保留 `NotImplementedError`。一个测试方法可能有多个 `subTest`，所以报错条数可能多于测试方法数。默认回归只发现 `test_*.py`，请显式执行上面的练习命令。整份 `retrieval_lab.py` 还包含第 05B 题的 RRF 测试。

## 完成后怎么接下去

1. 开始 [03D · IndexBuilder.build](../src/agent_rag/ingestion.py)。先跑 `./agent-rag/infra/test.sh tests.ingestion_lab.IndexTests`，理解为什么向量数量异常时不能发布半份快照。
2. 换成真实 BGE，固定 [20 道题](../examples/questions.csv)。对照 q14 和 q16，它们文字相同，权限不同。q16 可以搜到其他公开片段，却绝不能出现 ops 私有片。回答器应在缺少证据时拒答。
3. 保存每题的授权范围、快照、空间标识、前 k 个切片编号及得分。后续按[向量索引评测方法](vector-index.md#如何评测)比较精确检索和近似检索。依赖 Python `cosine` 调用次数的测试只约束当前手写版本，未来加速后端应比较结果和权限。
