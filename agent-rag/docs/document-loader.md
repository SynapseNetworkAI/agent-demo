# 练习 01 · 手写 DocumentLoader 文档加载器

[项目首页](../README.md) · [学习计划](learning-plan.md) · [入库架构](architecture.md#1-资料入库) · [逐单元评测](evaluation-guide.md)

本节从一个具体问题开始。两个 Worker 看到了相同的候选任务，谁可以执行？打开 [worker.md](../examples/corpus/worker.md)，第一节写明，只有通过 `claim` 取得租约的 Worker 才可以执行。

假如加载时丢掉了章节标题，后面就难以定位这条规定。假如只返回一段字符串，后续还得重新查它来自哪个版本、谁能看。**本节要把一份带来源信息的文件，变成一份正文可用、来源可追溯的 `Document`。**

先读测试，再分步手写。需要核对时再展开[完整参考实现](#完整参考实现)。全程用本地文件，不需要 API Key、向量数据库或大模型。

## 1. 先看它在哪里执行

```mermaid
flowchart TD
    A["application.toml 指定资料清单"] --> B["load_lab 读取 sources.csv，核对路径"]
    B --> C["Source 文档元数据"]
    C --> D["DocumentLoader.load 读取与清洗"]
    D --> E["Document 来源与正文"]
    E --> F["Splitter.split 生成 Chunk"]
    F --> G["Embedder.encode 与索引发布"]
    G --> H["按权限检索与排序"]
    H --> I["回答或继续检索，核对引用"]
    style D fill:#185c9d,color:#fff
    style E fill:#17634d,color:#fff
```

图中蓝色是本节要写的方法，绿色是它的返回值。`load` 调试命令到这里就结束，只读取清单中第一份资料作为示例。后续练习由 `IndexBuilder.build` 串联多篇文档的加载、切片与建库。

| 打开文件 | 重点看什么 |
| --- | --- |
| [sources.csv](../examples/sources.csv) | 第一行数据的 `doc_id` 为 `worker`，相对路径为 `corpus/worker.md` |
| [lab.py](../src/agent_rag/lab.py) | `load_lab` 解析路径，检查文件位于教学语料目录，组装 `Source`，并单独校验题目和证据 |
| [__main__.py](../src/agent_rag/__main__.py) | `DocumentLoader().load(lab.sources[0])` 是手动调试入口 |
| [models.py](../src/agent_rag/models.py) | `Source`、`Document`、`Chunk` 三个数据对象 |
| [ingestion.py](../src/agent_rag/ingestion.py) | 本节只写 `DocumentLoader.load`，保留其余练习 |
| [ingestion_lab.py](../tests/ingestion_lab.py) | `LoaderTests` 定义读取与清洗应该满足的条件 |

`check` 会核对清单和题目引用的章节，但不会执行 `DocumentLoader.load`。清单检查通过后，还要单独测加载器。`questions.csv` 只供评测，标准答案不能进入文档索引。

## 2. 搞清楚输入和输出

```python
def load(self, source: Source) -> Document:
    ...
```

- `DocumentLoader()` 创建加载器实例。调用实例方法时 Python 自动传入 `self`。
- `source: Source` 表示调用者传入一个 `Source` 对象。`source.path` 已经是 `pathlib.Path`，可以直接读文件。
- `-> Document` 是返回类型提示。执行到 `return` 才会得到实际对象。

以第一份资料为例，在调试器里可以观察这些值。

| 表达式 | 预期或含义 |
| --- | --- |
| `source.doc_id`、`source.version` | `worker`、`v1`，用来区分文档及其历史版本 |
| `source.path.name`、`source.path.suffix` | `worker.md`、`.md` |
| `source.title`、`source.updated_at` | `Worker 领取任务`、`2026-12-26` |
| `source.tenant`、`source.group` | `lab`、`public`，留给后续访问控制 |
| `doc.source` | 保留传入的来源对象 |
| `doc.text` | 清洗后的正文，开头应为 `## 候选与领取` |

[Document 的定义](../src/agent_rag/models.py)中用了 `field(repr=False)`。直接打印 `doc` 时看不到正文是正常的，调试教学样本可以看 `repr(doc.text[:40])`。这项设置只影响默认对象表示，不能阻止其他代码直接访问 `doc.text`。参见 [Python 数据类字段说明](https://docs.python.org/zh-cn/3.12/library/dataclasses.html#dataclasses.field)。

## 3. 先跑两条测试

以下命令都在仓库根目录 `agent-demo` 执行。第一次使用项目时，先按 [README 的环境准备](../README.md#现在能跑什么) 安装依赖。

```bash
./agent-rag/infra/start.sh check
./agent-rag/infra/test.sh tests.ingestion_lab.LoaderTests
```

打开 `LoaderTests.test_read`，关注这两段文本。用 `repr` 形式显示时，空行、缩进、隐藏字符都看得见。

```text
输入    '\ufeff## 领取\r\n\r\n    claim\r'
期望    '## 领取\n\n    claim\n'
```

这一题要求同时做到四件事。去掉开头的 BOM，统一换行，保留空行和 `claim` 前的四个空格，并让 `doc.source == source` 成立。第二题 `test_reject_empty` 用只有空格和换行的 TXT 文件，要求抛出 `ValueError`。

测试用 `TemporaryDirectory()` 创建临时目录，`replace(SOURCE, path=path)` 复制来源对象并换成临时文件。这样既能读写真正的文件，又不会修改样本原文。用 `write_bytes` 写入指定字节，能准确构造不同换行符。

如果回溯已进入 `ingestion.py` 并显示 `NotImplementedError: 01 读取与清洗`，说明测试已找到目标方法。即使前面已成功读出 `text`，执行到这个占位异常仍会中断。

## 4. 分五步手写

```mermaid
flowchart TD
    A["取得 source.path"] --> B{"后缀为 .md 或 .txt？"}
    B -->|否| C["ValueError，说明文件格式和路径"]
    B -->|是| D["read_text 读取、解码、统一换行"]
    D -->|文件或编码错误| E["附加路径，保留异常向上抛出"]
    D -->|成功| F{"去掉首尾空白后还有内容？"}
    F -->|否| G["ValueError，说明正文为空"]
    F -->|是| H["返回 Document，使用未 strip 的 text"]
```

### 第一步　获取路径并检查文件类型

```python
path = source.path
if path.suffix.lower() not in {".md", ".txt"}:
    raise ValueError(f"不支持的文档格式 {path}")
```

`suffix` 包含前面的点。`lower()` 让 `.MD` 和 `.md` 走相同逻辑。集合 `{".md", ".txt"}` 写明第一版支持的后缀。文件扩展名只能用来选择解析方式，无法保证正文的编码正确。PDF、Word 需要各自的解析器。

### 第二步　读出正文

```python
text = path.read_text(encoding="utf-8-sig")
```

这一行涉及两个独立机制。`utf-8-sig` 负责解码和处理开头的 BOM。文本模式的通用换行处理将 `\r\n`、`\r` 统一成 `\n`，原有的 `\n` 保持不变。读取完成后 `read_text` 会关闭文件。

参考 [Python 的 Path.read_text](https://docs.python.org/zh-cn/3.12/library/pathlib.html#pathlib.Path.read_text) 和 [open 的 newline 参数](https://docs.python.org/zh-cn/3.12/library/functions.html#open)。

### 单独实验　utf-8-sig 到底去掉了什么

BOM 是 Byte Order Mark 的缩写。UTF-8 没有大小端之分，有些写入工具仍会在最前面加三个字节 `EF BB BF`，作为 UTF-8 的标记。`sig` 指 signature，即签名。

```text
普通 UTF-8       E4 BD A0   E5 A5 BD
                   你          好
带 BOM 的 UTF-8  EF BB BF   E4 BD A0   E5 A5 BD
                   BOM         你          好
```

下面的小实验可独立运行。先猜猜 `startswith("##")` 的结果。

```python
data = b"\xef\xbb\xbf" + "## 领取".encode("utf-8")

for encoding in ("utf-8", "utf-8-sig"):
    text = data.decode(encoding)
    print(encoding, repr(text), len(text), text.startswith("##"))
```

```text
utf-8 '\ufeff## 领取' 6 False
utf-8-sig '## 领取' 5 True
```

普通 `utf-8` 会把那三个字节解码为一个不可见的 `\ufeff` 字符。此时第一个字符并非 `#`，按行首判断的标题解析器就可能漏掉第一节。`utf-8-sig` 在文件开头有标记时跳过它，没有标记时也能正常读取 UTF-8。它不会自动识别 GBK 等其他编码，也不会删除正文中间的 `\ufeff`。

读取和写入有区别。用 `utf-8-sig` 写一个新文件时会加上签名。自行生成普通 UTF-8 样本通常用 `utf-8`。这里的 `decode` 只演示解码，单独对字节解码不会替你统一换行。参见 [Python 编解码器文档](https://docs.python.org/zh-cn/3.12/library/codecs.html#module-encodings.utf_8_sig)。

### 第三步　给读取异常补充文件路径

把第二步的读取语句放进下面的 `try` 中，只读一次。

```python
try:
    text = path.read_text(encoding="utf-8-sig")
except (OSError, UnicodeDecodeError) as exc:
    exc.add_note(f"读取文档 {path} 失败")
    raise
```

文件缺失、权限不足属于 `OSError` 的子类。编码损坏会触发 `UnicodeDecodeError`。批量处理文档时，单看“第几个字节解码失败”很难找到文件。Python 3.11 起提供的 [add_note](https://docs.python.org/zh-cn/3.12/library/exceptions.html#BaseException.add_note) 会让标准回溯显示额外说明。单独的 `raise` 保留原异常和调用栈，方便上层区分错误。不要捕获后返回空字符串，否则下游会把读取故障当成空文档。

### 第四步　判断正文是否为空

```python
if not text.strip():
    raise ValueError(f"文档内容为空 {path}")
```

`strip()` 返回去掉首尾空白后的字符串。`"  \n".strip()` 的结果是空字符串，在 `if` 里为假。这里仅用临时结果判断是否有内容，保留 `text` 本身。若写成 `text = text.strip()`，文首代码缩进或最后的换行就可能消失。详见 [Python 字符串 strip](https://docs.python.org/zh-cn/3.12/library/stdtypes.html#str.strip)。

### 第五步　保留来源并返回正文

```python
return Document(source=source, text=text)
```

删除 `load` 里的占位异常。不要删除其他练习的占位语句。后续切片的 `start` 和 `end` 相对于这份清洗后的 `doc.text`，按 Python 字符下标计算。去过 BOM、统一过换行的正文位置可能和原文件的字节位置不同。

## 完整参考实现

<details>
<summary>自己写完后展开核对，尤其注意异常路径和返回值</summary>

文件 [ingestion.py](../src/agent_rag/ingestion.py) 已经导入 `Source` 和 `Document`。下面展示完整类，直接在已有类中补齐方法即可。

```python
class DocumentLoader:
    def load(self, source: Source) -> Document:
        """读取 UTF-8 Markdown 或 TXT，保留来源和正文结构。"""
        # 上游已将相对路径解析为 Path，这里只判断是否支持该格式。
        path = source.path
        if path.suffix.lower() not in {".md", ".txt"}:
            raise ValueError(f"不支持的文档格式 {path}")

        try:
            # 解码时跳过开头的 BOM，文本模式同时统一换行符。
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            # 保留异常类型和堆栈，补充是哪一份文档读取失败。
            exc.add_note(f"读取文档 {path} 失败")
            raise

        # 只用 strip 的结果检查空白，保留原文缩进与尾部换行。
        if not text.strip():
            raise ValueError(f"文档内容为空 {path}")

        # 后续所有切片都能从这份正文定位回具体文档和版本。
        return Document(source=source, text=text)
```

</details>

## 5. 验收与排错

### 跑单元测试和真实样本

```bash
# 先单独验证第一条测试，再运行整个加载器测试类。
./agent-rag/infra/test.sh tests.ingestion_lab.LoaderTests.test_read
./agent-rag/infra/test.sh tests.ingestion_lab.LoaderTests

# 用项目真实的教学文档进行一次完整读取。
./agent-rag/infra/start.sh load
```

两项测试应通过。使用本教程对应的 `lab-v1` 样本时，最后一条命令应输出如下两行。

```text
清单校验通过 | lab-v1 | 5 篇 | 20 题 | 5 道应拒答
worker | Worker 领取任务 | 191 字符
```

`191` 是当前样本清洗后的字符数。以后文档内容可能变化，不要在加载器中硬编码这个数字。默认 `./agent-rag/infra/test.sh` 只发现 `test_*.py`，本练习的 `ingestion_lab.py` 需要显式指定。

### 在 PyCharm 单步调试

用 PyCharm 打开仓库根目录 `agent-demo`，解释器选择根目录的 `.venv/bin/python`。下面的路径相对于仓库根目录。

| 配置项 | 跑一条单元测试 | 跑真实文档 |
| --- | --- | --- |
| 运行方式 | Python tests / unittest | Python / Module name |
| 目标 | `tests.ingestion_lab.LoaderTests.test_read` | `agent_rag` |
| 参数 | 留空 | `load` |
| 工作目录 | `agent-rag` | `agent-rag` |

1. 在 [test_read](../tests/ingestion_lab.py) 或 [命令入口](../src/agent_rag/__main__.py) 的 `DocumentLoader().load(...)` 一行加断点。
2. 用 Debug 启动，进入 `load`。先观察 `source.path`。单元测试读临时的 `demo.md`，真实入口读 `worker.md`。
3. 执行完 `read_text` 后观察 `repr(text[:40])`。注意换行和缩进。单步返回调用方，检查 `doc.source.doc_id` 和 `len(doc.text)`。

| 看到的现象 | 可以先检查什么 |
| --- | --- |
| `Can't get an importable name for PyFile:ingestion_lab.py` | PyCharm 还没进入测试。确认 `agent-rag`、`agent-rag/src` 为 Sources Root，工作目录为 `agent-rag`。旧配置若省略了 `tests.`，重新建立上表的测试配置 |
| `ModuleNotFoundError: No module named 'tests.ingestion_lab'` | 多个子项目都叫 `tests`。先确认工作目录、完整测试名与实际导入的测试包路径，再用仓库测试脚本对照 |
| `ModuleNotFoundError: No module named 'agent_rag'` | 检查是否使用仓库虚拟环境、`agent-rag/src` 是否可导入。缺少公共 SDK 时再核对 `agent-harness/src` 和工作区依赖 |
| `NotImplementedError: 01 读取与清洗` | 测试已进入 `load`，检查方法末尾是否仍保留占位异常 |
| `NoneType` 没有 `source` 属性 | 方法走到了末尾却没有执行 `return Document(...)` |
| 断言中出现 `\ufeff` 或少了末尾的 `\n` | 检查读取编码，确认没有将 `strip()` 的结果写回正文 |

### 自己补一组边界测试

现有两条测试覆盖正常读取和纯空白。下一步可以在 `LoaderTests` 中补充下列用例，使用临时目录隔离测试数据。

| 构造输入 | 预期表现 | 要验证的风险 |
| --- | --- | --- |
| 无 BOM 的 `note.TXT`，正文为 `"    hello\n"` | 结果逐字相同 | 大写扩展名可用，首行缩进未丢失 |
| 只有 BOM 的文件 | `ValueError` | 去掉标记后没有正文 |
| `bad.md` 的字节为 `b"\xff"` | `UnicodeDecodeError`，异常备注含文件路径 | 不静默跳过坏字节 |
| 直接传入路径不存在的 `Source` | `FileNotFoundError` | 加载器保留原始错误。若先走清单校验，可能在上游就被拒绝 |
| 后缀为 `.pdf` 的文件 | `ValueError` | 在读取前拦截暂不支持的格式 |

## 6. 本节完成后

能解释 `Source → Document`，两条单元测试通过，`load` 能读出第一篇教学文档，就可以进入 [练习 02 · 手写 FixedWindow.split](fixed-window.md)。先拿 `0123456789` 手算长度 5、重叠 2 的三个区间，再运行 `./agent-rag/infra/test.sh tests.ingestion_lab.ChunkTests.test_offsets`。下一节要验证每一片都能通过 `doc.text[start:end]` 取回。

继续阅读 [切分边界实验](evaluation-guide.md#切分边界实验) 和 [八周学习计划](learning-plan.md)。
