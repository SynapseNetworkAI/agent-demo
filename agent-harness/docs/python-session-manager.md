# 从 SessionManager 学 Python 会话管理

[看执行顺序](#order) · [看五个语法点](#syntax) · [对照源码](#source) · [理解增量保存](#incremental) · [排查异常](#errors) · [跑离线实验](#lab) · [复习自测](#review)

在 [engine.py](../src/agent_harness/engine.py) 的 `run_from_config()` 末尾，你会看到这几行。

```python
sessions = SessionManager(settings.session)
with sessions.open(session_id) as session:
    return run(prompt, model, registry.tools(), max_steps=steps,
               timeout=settings.agent.timeout, session=session)
```

这段入口代码里没有调用 `save_turn()`。如果 `run()` 算出了答案，谁来保存会话？如果数据库写入失败，调用者还能收到答案吗？

**先算出答案，再退出 `with`，最后把答案交给调用者。** 在 SQLite 模式下开启 `auto_save` 时，[SessionManager.open()](../src/agent_harness/session/manager.py) 把保存写在了 `yield session` 后面。正常退出时 Python 恢复这段代码。如果保存抛出异常，调用者收到的是异常，原来准备返回的答案不会交付。

<a id="order"></a>

## 1. 顺着一次提问看两次返回

假设会话 ID 是 `study`，数据库里没有这个会话，模型直接返回 `Answer("你好！")`。图中按 SQLite 自动保存成功的情况展开。

```mermaid
sequenceDiagram
    participant C as 调用者
    participant E as run_from_config
    participant O as SessionManager.open
    participant D as SQLiteSessionStore
    participant R as run
    C->>E: 提问「你好」
    E->>O: 进入 with，启动生成器
    O->>D: 打开连接并 load("study")
    D-->>O: 没有记录
    O->>O: new("study")
    O-->>E: yield session，暂停在这里
    E->>R: run(..., session=session)
    R->>R: 追加 user、请求模型、追加 assistant
    R-->>E: 第一次返回，得到「你好！」
    E->>O: 正常退出 with，恢复生成器
    O->>D: save_turn 提交本轮完整消息
    D-->>O: 提交两条消息
    O->>D: 退出内层 with，关闭连接
    O-->>E: 退出完成
    E-->>C: 第二次返回，交付「你好！」
```

- **第一次返回**发生在 `run()` 的 `return decision.text`。此时 `run_from_config()` 已经拿到字符串，仍需完成外层 `with` 的退出流程。
- **第二次返回**是 `run_from_config()` 把字符串交给调用者。中间的保存和关闭连接都已经顺利结束。

读代码时，可以先把上面的 `return run(...)` 在脑中展开成下面的写法。这里仅演示本项目正常返回的路径。

```python
with sessions.open(session_id) as session:
    answer = run(prompt, model, registry.tools(), max_steps=steps,
                 timeout=settings.agent.timeout, session=session)

# 执行到这里时，退出逻辑已经完成。
return answer
```

即使 `run()` 内部循环了多轮，执行了好几次工具调用，这一层 `with` 也只进入一次、退出一次。当前实现不会在每次 `model.decide()` 后自动保存。

<a id="syntax"></a>

## 2. 把五个语法点拆开

| 写法 | 在这里做什么 | 观察位置 |
| --- | --- | --- |
| `with` | 进入代码块前准备资源，离开时执行退出逻辑 | `run_from_config()` |
| `as session` | 把进入时得到的对象绑定给变量 `session` | `with` 后面的变量名 |
| `yield session` | 交出会话并暂停，保留局部变量，等待恢复 | `open()` 的各个分支 |
| `@contextmanager` | 让生成器函数能创建支持 `with` 的上下文管理器 | `open()` 的上一行 |
| `@staticmethod` | 调用方法时不自动传入实例或类 | `new()` 的上一行 |

下面四个小实验可以分别运行。前两个只用 Python 标准功能，后两个用项目里的会话对象。项目环境的运行命令见[第 6 节](#lab)。

### 2.1 `with` 和 `as` 分别做了什么？

一个支持同步 `with` 的对象提供两个方法。`__enter__()` 准备资源并返回一个值，`__exit__()` 处理退出。先自己写一个类，观察 `return` 前后的打印顺序。

<!-- example: enter-exit -->
```python
class Trace:
    def __enter__(self):
        print("1 进入")
        return "study"  # as name 接收这个字符串

    def __exit__(self, exc_type, exc_value, traceback):
        print("3 退出，异常类型为", exc_type)
        return False  # 如果代码块抛出异常，就让它继续向外传播


def ask():
    with Trace() as name:
        print("2 使用", name)
        return "你好！"


print("4 调用者收到", ask())
```

```text
1 进入
2 使用 study
3 退出，异常类型为 None
4 调用者收到 你好！
```

这里 `Trace()` 是上下文管理器，`name` 拿到的是 `__enter__()` 返回的字符串。对应到项目，`sessions.open("study")` 创建上下文管理器，`as session` 拿到生成器交出的会话对象。变量名可以换成 `chat`，传入引擎时相应写成 `session=chat`。

| 离开方式 | Python 如何处理 `__exit__()` |
| --- | --- |
| 正常走完、`return`、`break` 或 `continue` 离开块 | 传入三个 `None`，等退出逻辑执行完再继续原来的控制流程 |
| 异常传出代码块 | 传入异常类型、异常对象和回溯信息。返回真值可以抑制异常，返回 `False` 或 `None` 则继续传播 |
| `__enter__()` 自己抛出异常 | 这一层没有成功进入，不调用这一层的 `__exit__()` |

这套规则由 [Python 的 with 语句](https://docs.python.org/zh-cn/3.12/reference/compound_stmts.html#the-with-statement) 定义。具体执行保存、关闭连接还是打印日志，取决于各自的退出逻辑。

### 2.2 `yield` 在哪里暂停，又从哪里继续？

函数体里包含 `yield` 时，调用这个生成器函数会先得到一个生成器对象。每次调用 `next()`，它才往前运行一段。

<!-- example: generator -->
```python
def numbers():
    n = 10
    print("开始")
    yield n         # 第一次暂停，保留 n
    n += 1
    yield n         # 第二次暂停，n 已经是 11
    print("执行完毕")


g = numbers()
print("已创建生成器")
print(next(g))
print(next(g))
print(next(g, "没有下一个值"))
```

```text
已创建生成器
开始
10
11
执行完毕
没有下一个值
```

第一次 `next(g)` 运行到 `yield n`，第二次从它后面继续。第三次运行到函数末尾，`next(g, 默认值)` 返回默认值。省去默认值会抛出 `StopIteration`，表示迭代结束。

在生成器里，`return` 会结束这次迭代，`yield` 会保留暂停位置和局部变量。这解释了为什么 `open()` 恢复后还能访问同一个 `store`、`config` 和 `session`。可查阅 [Python 的 yield 表达式](https://docs.python.org/zh-cn/3.12/reference/expressions.html#yield-expressions)。

### 2.3 `@contextmanager` 让谁负责恢复生成器？

函数定义上方的 `@...` 是装饰器语法。对下面的函数，写 `@contextmanager` 相当于在定义后执行 `open_demo = contextmanager(open_demo)`。它替我们实现了第 2.1 节看到的进入和退出方法。

<!-- example: manager -->
```python
from contextlib import contextmanager

from agent_harness.contracts import Message
from agent_harness.session import SessionManager


@contextmanager
def open_demo():
    original = SessionManager.new("study")
    print("1 准备会话")
    try:
        yield original  # 暂停，外面的 chat 指向 original
        print("3 正常退出，消息数", len(original.snapshot()))
    finally:
        print("4 清理资源")


manager = open_demo()
print("0 已创建管理器")
with manager as chat:
    chat.append(Message("user", "你好"))
    print("2 追加消息")
```

```text
0 已创建管理器
1 准备会话
2 追加消息
3 正常退出，消息数 1
4 清理资源
```

1. 调用 `open_demo()` 创建管理器。此时函数体还没运行。
2. 进入 `with` 时，管理器相当于对内部生成器调用一次 `next()`，运行到 `yield original`，把交出的对象绑定给 `chat`。
3. 正常退出时，管理器再次推进生成器，从 `yield` 后继续，直到函数结束。
4. 如果在打印“2 追加消息”后加入 `raise RuntimeError("失败")`，管理器会把异常从暂停的 `yield` 处重新抛出。“3 正常退出”会跳过，“4 清理资源”仍会打印，异常继续向外传播。

**`as` 绑定的是同一个对象。** `chat.append(...)` 改变了 `original` 里的消息列表。如果把它换成 `chat = SessionManager.new("other")`，只会让变量 `chat` 指向另一个对象，原会话依然是空的。实际引擎也依靠这一点，把 `session` 赋给 `history` 后追加消息。

[contextlib.contextmanager](https://docs.python.org/zh-cn/3.12/library/contextlib.html#contextlib.contextmanager) 要求一次成功使用只交出一个值。按正常路径在交出值之前就结束会报 `RuntimeError: generator didn't yield`，退出时又交出第二个值会报 `RuntimeError: generator didn't stop`。每次进入都重新调用 `sessions.open(...)`，不要复用上一次已经退出的管理器对象。

### 2.4 为什么 `new()` 用 `@staticmethod`，而 `open()` 需要 `self`？

`new()` 只根据传入的 ID 构造 [InMemorySession](../src/agent_harness/session/in_memory.py)。省略 ID 时，构造函数会生成 UUID。创建会话用不到 `self.config`，所以直接通过类名就可以调用。

<!-- example: static -->
```python
from agent_harness.contracts import Message
from agent_harness.session import SessionManager

first = SessionManager.new("study")
second = SessionManager.new("study")
first.append(Message("user", "你好"))

print("ID 相同", first.session_id == second.session_id)
print("对象相同", first is second)
print("各自的消息数", len(first.snapshot()), len(second.snapshot()))
```

```text
ID 相同 True
对象相同 False
各自的消息数 1 0
```

| 方法类型 | Python 自动传入什么 | 什么时候用 |
| --- | --- | --- |
| 实例方法 | 通过实例调用时传入 `self` | `sessions.open("study")` 要读取这个实例的配置 |
| 静态方法 `@staticmethod` | 不传入隐式首参 | `SessionManager.new("study")` 只需要显式参数 |
| 类方法 `@classmethod` | 传入类 `cls` | 例如以后写 `from_config(cls, config)`，可以用 `cls(config)` 构造实例 |

因此源码中的 `self.new(session_id)` 也能正常使用，Python 只传递 `session_id`。静态方法没有缓存功能。想恢复同一 ID 的历史，需要使用配置为 SQLite 的 `sessions.open("study")`。参见 [Python 的 staticmethod](https://docs.python.org/zh-cn/3.12/library/functions.html#staticmethod)。

<a id="source"></a>

## 3. 回到 SessionManager 源码

下面是 [session/manager.py](../src/agent_harness/session/manager.py) 的完整代码。第一遍只找 `yield` 和 `return`，第二遍再读配置分支。代码里用到了包内相对导入，想单独运行请使用[第 6 节的实验](#lab)。

```python
"""管理一次任务使用的会话，让上层只操作 Session 接口。"""

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import groupby

from ..config import SessionConfig, get_settings
from .in_memory import InMemorySession
from .session import Session


class SessionManager:
    """只持有配置，不在不同任务之间共享可变的会话或数据库连接。"""

    def __init__(self, config: SessionConfig | None = None) -> None:
        # 启动入口传入已解析的配置，独立使用时才读取缓存的默认配置。
        self.config = config if config is not None else get_settings().session

    @staticmethod
    def new(session_id: str | None = None) -> Session:
        """创建独立的临时会话，不读取配置，也不打开数据库。"""
        return InMemorySession(session_id)

    @contextmanager
    def open(self, session_id: str | None = None) -> Iterator[Session]:
        """按配置恢复或新建会话。仅在 with 正常结束且开启自动保存时写回。"""
        if session_id is not None and not session_id.strip():
            raise ValueError("会话 ID 不能为空")

        config = self.config
        if config.storage == "memory":
            yield self.new(session_id)
            return
        if config.storage != "sqlite":
            raise ValueError(f"未知会话存储类型 {config.storage}")

        # 关闭保存时仍允许恢复已有会话。没有可读取的记录时避免创建数据库。
        if not config.auto_save and (session_id is None or not config.database.exists()):
            yield self.new(session_id)
            return

        from .sqllite import SQLiteSessionStore

        # 记录模型实际读取的历史长度。这里只取列表长度，不复制已有消息。
        with SQLiteSessionStore(config.database) as store:
            session: Session | None = store.load(session_id) if session_id is not None else None
            if session is None:
                session = self.new(session_id)

            start = session.message_count
            # 引擎异常离开 with 时跳过写入，内层 with 仍会关闭连接。
            yield session
            if not config.auto_save:
                return

            # 只处理本次 with 新增的尾部。正常 Agent Loop 的每条消息都有 turn_id。
            additions = session.snapshot(start)
            if any(m.turn_id is None for m in additions):
                # 手工插入了会话级消息，走完整快照校验以保留它们的相对顺序。
                store.save(session)
                return

            # 一个 with 可以连续执行多个 run。按追加顺序分组，每一轮单独提交。
            for turn_id, group in groupby(additions, key=lambda m: m.turn_id):
                assert turn_id is not None
                messages = tuple(group)
                store.save_turn(session.session_id, turn_id, messages, expected_position=start)
                start += len(messages)
```

### 3.1 三处 `yield`，一次调用会经过几处？

沿着任意一条成功进入的路径走，只会经过一处。前两个分支在恢复执行时立刻 `return`，后面的 SQLite 逻辑不会再运行。图中 A、B、C 对应源码里从上到下的三个 `yield`。

```mermaid
flowchart TD
    Start["进入 sessions.open 的 with"] --> ID{"显式传入了空白 ID？"}
    ID -->|是| Invalid["抛出 ValueError，跳过业务代码"]
    ID -->|否| Backend{"storage"}
    Backend -->|memory| A["A · 新建内存会话并 yield"]
    Backend -->|未知类型| Invalid
    Backend -->|sqlite| Read{"auto_save 为假且<br/>（无 ID 或数据库不存在）？"}
    Read -->|"是，无法恢复"| B["B · 新建内存会话并 yield"]
    A --> Finish["运行引擎，正常退出后直接 return"]
    B --> Finish
    Read -->|否| Open["打开 SQLite 连接"]
    Open --> Load{"提供了 ID？"}
    Load -->|是| Found{"load 找到会话？"}
    Load -->|否| New["new 创建会话"]
    Found -->|否| New
    Found -->|是| C["C · yield session"]
    New --> C
    C --> Next["运行引擎，退出路径见第 5 节"]
```

| 配置和输入 | 进入时 | 正常退出时 |
| --- | --- | --- |
| `storage="memory"` | 每次都新建，即使 ID 相同 | 直接结束 |
| SQLite 关闭自动保存，且满足“未传 ID”或“数据库文件不存在”中的任一条件 | 使用临时会话，不创建数据库 | 直接结束 |
| SQLite 关闭自动保存，已传 ID 且文件存在 | 尝试加载，查不到就新建 | 关闭连接，跳过消息保存 |
| SQLite 开启自动保存 | 有 ID 就尝试加载，无记录或未传 ID 就新建 | 保存会话，再关闭连接 |

读这段源码时，还可以留意 ID 校验和返回值类型。

- `None` 表示未提供 ID，允许生成新 ID。显式传入 `""` 或 `"   "` 会在进入 `with` 时触发校验错误。只调用 `sessions.open("   ")` 还没有运行生成器的校验代码。
- `Iterator[Session]` 描述被装饰的生成器会交出什么类型。使用装饰后的方法时写 `with sessions.open(...) as session`，由管理器推进生成器。业务代码直接调用 `session.append(...)` 即可。

### 3.2 为什么 `open()` 能看到 `run()` 新增的消息？

读 [engine.run()](../src/agent_harness/engine.py) 在进入循环前执行的代码。

```python
history = session if session is not None else SessionManager.new()
turn_id = str(uuid4())
history.append(Message("user", prompt, turn_id=turn_id))
```

传入会话时，`history is session` 为真。生成器保留的 `session`、`as session` 绑定的变量、引擎里的 `history` 都指向同一个 [InMemorySession](../src/agent_harness/session/in_memory.py) 对象。`run()` 的返回值只需要包含答案文本，新增消息已经留在这个对象里。

例如，模型先要求查磁盘，拿到结果后才回答。假设初始历史为空，退出时 `session.snapshot()` 有四条消息。

| 顺序 | role | 谁追加了什么 |
| --- | --- | --- |
| 1 | `user` | 引擎记录用户的“磁盘还剩多少” |
| 2 | `assistant` | 引擎记录模型提出的工具调用和调用 ID |
| 3 | `tool` | 引擎记录同一调用 ID 对应的工具结果 |
| 4 | `assistant` | 引擎记录模型给出的最终回答 |

当你直接调用 `run(...)` 且省略 `session`，引擎会自己创建一个临时会话。即使外面有一个已打开的 `with`，也要记得显式传入 `session=session`，否则引擎会写到另一个对象里。

这里还要分清项目里的两个“上下文”。Python 上下文管理器负责进入与退出代码块。[项目的 ContextManager](../src/agent_harness/context/manager.py) 用于选择发给模型的消息。即使某一轮模型只看见筛选后的历史，`save_turn()` 收到的依旧是原会话中本轮产生的全部消息。

## 4. 三层 `with` 各负责哪件事？

从外到内看，打开会话、持有连接、提交一批消息分别由不同对象负责。

| 所在位置 | 管理的范围 | 退出时做什么 |
| --- | --- | --- |
| [engine.py](../src/agent_harness/engine.py) 的 `with sessions.open(...) as session` | 一次任务 | 恢复 `open()`，根据异常状态和配置决定是否保存 |
| [manager.py](../src/agent_harness/session/manager.py) 的 `with SQLiteSessionStore(...) as store` | 从加载历史到任务结束的一条连接 | `SQLiteSessionStore.__exit__()` 调用 `close()` |
| [store.py](../src/agent_harness/session/sqllite/store.py) 的 `with self._db` | 一次 `save_turn()` 中的写事务 | 提交已开启的事务，写入出错则回滚 |

最内层只在保存时执行。当前实现进入 `save_turn()` 后才通过 `BEGIN IMMEDIATE` 开启写事务，所以等待模型和执行工具期间，存储对象持有连接，但还没有开启这次保存的写事务。[SQLite 连接上下文管理器](https://docs.python.org/zh-cn/3.12/library/sqlite3.html#how-to-use-the-connection-context-manager) 处理事务，关闭连接由存储类显式完成。

再看 `SQLiteSessionStore` 里的两个方法，就能找到第 2.1 节中 `Trace` 的实际用法。

```python
def close(self) -> None:
    """显式释放数据库连接。"""
    self._db.close()

def __exit__(self, exc_type, exc_value, traceback) -> None:
    self.close()
```

这个类从 [AbstractContextManager](https://docs.python.org/zh-cn/3.12/library/contextlib.html#contextlib.AbstractContextManager) 继承了默认的 `__enter__()`，它返回 `self`，所以 `as store` 拿到的就是存储对象。`__exit__()` 只负责关闭连接，隐式返回 `None`，会让未处理的异常继续传给上层。

<a id="incremental"></a>

### 4.1 配置选了 SQLite，为什么仍然需要 InMemorySession？

在 [application.toml](../config/application.toml) 的 `[session]` 下，`storage` 决定是否使用持久化存储。引擎在两种模式下都向 [InMemorySession](../src/agent_harness/session/in_memory.py) 追加消息。

| 配置 | 进入 `with` | 引擎运行中 | 正常退出 |
| --- | --- | --- | --- |
| `storage = "memory"` | 创建空会话 | 追加到内存列表 | 不写库，下次打开同名会话仍从空列表开始 |
| `storage = "sqlite"` 且 `auto_save = true` | 按 ID 把旧记录恢复到内存，查不到就新建 | 追加到同一个列表 | 按完整问答逐轮提交到 SQLite |
| `storage = "sqlite"` 且 `auto_save = false` | 有 ID 和数据库文件时仍可恢复 | 追加到同一个列表 | 不保存本次新增消息 |

读代码可以按三个对象的职责来找。

- [SessionManager](../src/agent_harness/session/manager.py) 决定何时打开存储、何时保存、何时退出。
- [会话存储接口和辅助函数](../src/agent_harness/session/store.py) 约定保存方法，负责恢复内存会话、校验轮次完整性。
- [SQLiteSessionStore](../src/agent_harness/session/sqllite/store.py) 查询和分配消息位置，执行 SQL，管理事务。它通过 `Session` 接口使用会话，创建内存对象的细节留在会话层。

<a id="turn-id"></a>

### 4.2 两次提问、四次模型决策、八条消息

看 [两次连续提问的测试](../tests/session/test_session_manager.py) 中的 `test_two_questions_with_two_tool_calls_keep_message_order`。两次都打开 `study`，第一次直接回答，第二次先查磁盘再查内存。表中用 `t1`、`t2` 代替真实的 UUID。“模型决策”列用来说明执行步骤，数据库里没有这一列。

| turn_id | 本次提问中的模型决策 | position | role | call_id | 内容 |
| --- | --- | --- | --- | --- | --- |
| t1 | 尚未调用模型 | 0 | user | 空 | 你好 |
| t1 | 第 1 次 | 1 | assistant | 空 | 你好！ |
| t2 | 尚未调用模型 | 2 | user | 空 | 磁盘和内存还剩多少？ |
| t2 | 第 1 次 | 3 | assistant | c1 | 请求调用 disk |
| t2 | 本地执行 | 4 | tool | c1 | 10 GiB |
| t2 | 第 2 次 | 5 | assistant | c2 | 请求调用 memory |
| t2 | 本地执行 | 6 | tool | c2 | 4 GiB |
| t2 | 第 3 次 | 7 | assistant | 空 | 磁盘剩余 10 GiB，内存剩余 4 GiB |

- `session_id` 标识整段会话。每次重新打开 `study` 可以得到新的 Python 对象，持久化的会话 ID 保持不变。
- `turn_id` 标识一次提问。[engine.run()](../src/agent_harness/engine.py) 在循环外生成一次 UUID，每次追加消息时显式传入。即使连续问相同的问题，两个 ID 也不同。每次模型决策占一个 `step`，下一次提问从 0 重新计步。
- `call_id` 配对一次本地工具请求和结果。当前引擎也用它检查重复执行。普通用户问题和最终回答的这个字段为空。
- `position` 从 0 开始，每追加一条消息就有一个新位置，跨提问连续。SQLite 用 `(session_id, position)` 作为主键，读取时按 `position` 排序。

成功执行 `run()` 后，可以用最终回答的 ID 查找整轮消息。下面的例子放在 `with` 块内、`run()` 返回之后。

```python
turn_id = session.snapshot()[-1].turn_id
assert turn_id is not None
for message in session.turn_messages(turn_id):
    print(message.role, message.call_id, message.text)
```

[InMemorySession.turn_messages()](../src/agent_harness/session/in_memory.py) 按原顺序筛选，不改变完整会话。独立的系统提示可以没有轮次。手动构造消息时，`append()` 只保存传入的字段。模型请求在 [to_chat_messages()](../src/agent_harness/models/chat_messages.py) 中组装，`turn_id` 留在本地。

默认数据库为 `data/sessions.sqlite3`。在 `agent-harness/` 目录先离线执行 [sql/schema.sql](../sql/schema.sql)。脚本重复执行会保留已有记录，旧表字段不会自动迁移。

```sh
../.venv/bin/python infra/init_db.py
sqlite3 -readonly data/sessions.sqlite3 ".tables"
```

应看到 `sessions`、`messages` 和 `context_summaries`。[open_database()](../src/agent_harness/session/sqllite/database.py) 用 `mode=rw` 打开已存在的数据库，检查三张表和唯一索引，并为当前连接启用外键检查。下面的 SQL 可以核对每轮实际写入的消息数和位置。表中示例的结果为第一轮 2 条、第二轮 6 条。

```sql
SELECT turn_id, MIN(position) AS first_position, COUNT(*) AS message_count
FROM messages
WHERE session_id = 'study' AND turn_id IS NOT NULL
GROUP BY turn_id
ORDER BY first_position;
```

<a id="save-turn"></a>

### 4.3 按完整轮次保存，为什么还要记住开始位置？

`turn_id` 解决“这是哪一次提问”，`expected_position` 解决“生成答案时依据了哪一版历史”。两个值分别用于查重和发现并发冲突。

以前的 `SessionProgress` 用弱引用表跟踪每个 Python 会话对象已经保存的消息数。现在打开会话时只取一次列表长度，退出后让 SQLite 判断这轮是否已经提交。即使切换连接或者重启进程，仍然能识别相同轮次的重试。

沿用第 4.2 节的例子，第二次提问时的实际数据如下。

| 时间点 | 数据 |
| --- | --- |
| 打开 `study` | 库里已有位置 0 和 1，`start = session.message_count = 2` |
| 引擎完成第二问 | 内存共 8 条，`session.snapshot(2)` 只取新增的 6 条 |
| 按连续的 `turn_id` 分组 | 得到一组，ID 为 `t2`，包括问题、两对工具消息和最终答案 |
| 提交 | `store.save_turn("study", "t2", messages, expected_position=2)` |
| 核对成功 | 一次事务插入位置 2 到 7。下一轮从 8 开始 |

在 [SessionManager.open()](../src/agent_harness/session/manager.py) 里，`groupby` 只对新增部分分组。即使会话有 10 万条消息，正常保存这轮也只需要处理新增的 6 条。**读取时依然会加载完整历史**，引擎的模型输入也由上下文策略单独决定。

正常引擎调用使用 [SQLiteSessionStore.save_turn()](../src/agent_harness/session/sqllite/store.py)。下面是它的主体。

```python
def save_turn(self, session_id: str, turn_id: str, messages: tuple[Message, ...],
              *, expected_position: int | None = None) -> None:
    """原子提交一轮。重试同一轮不重复写入，内容不同或历史过期时拒绝拼接。"""
    if not session_id.strip():
        raise ValueError("会话 ID 不能为空")
    validate_turn(turn_id, messages)
    with self._db:
        # 锁只覆盖查重、检查位置和写入。调用模型、执行工具时不占用写锁。
        self._db.execute("BEGIN IMMEDIATE")
        if self._already_saved(session_id, turn_id, messages):
            return

        start = self._next_position(session_id)
        # 两个请求可能读到同一份历史。排队拿到写锁后，仍需确认历史未变。
        if expected_position is not None and start != expected_position:
            raise SessionConflictError("会话已被其他请求更新，请重新加载后再提问")
        self._insert_messages(session_id, start, messages)
```

[validate_turn()](../src/agent_harness/session/store.py) 按当前串行引擎的约定，在拿写锁之前检查消息。必须以一条用户提问开头，以助手最终回答结束，中间允许零到多对工具请求和结果。所有消息的 `turn_id` 一致，工具请求和结果须按 `call_id` 和工具名配对。手动拼出的半轮或混合轮次会触发 `ValueError`。

为了保留手工构造会话的能力，仍可显式调用 `store.save(session)`。当新增消息里含有无轮次的记录（例如手工插入的系统提示）时，管理器也走这个入口。它会复制快照、核对全部已存前缀，再把新增记录放在同一事务里按顺序写入，成本随历史增长。普通 `run()` 产生的消息都有 `turn_id`，不会走这条路径。

### 4.4 两个请求同时写，谁能成功？

[建表脚本](../sql/schema.sql) 中的 `unique_turn_question` 只索引 `role = 'user' AND turn_id IS NOT NULL` 的记录。同一会话中，每轮只能有一条用户提问。工具和回答可以重复使用同一个 `turn_id`。

假设 A、B 都基于前 2 条历史生成回答，A 先取得写锁。A 提交了位置 2 到 7 的 6 条消息。轮到 B 拿锁时，数据库下一条的位置已变成 8。

| B 提交的内容 | 处理结果 |
| --- | --- |
| 同一个 `turn_id`，六条消息完全相同 | 已经写入过，直接成功，新增 0 条 |
| 同一个 `turn_id`，但回答、工具参数、原始响应或条数不同 | 抛出 `SessionConflictError`，保留原记录 |
| 新的 `turn_id`，预期位置还是 2 | 数据库位置为 8，抛出 `SessionConflictError`，避免拼入依据旧历史生成的回答 |
| 重新读取会话，基于 8 条消息生成新回答 | 预期位置为 8，可以提交 |

先查重再比对位置，才能处理“数据库已经提交，调用者没有收到成功通知”的情况。重试时复用同一份 `session_id`、`turn_id` 和完整消息，**不要重新执行 `run()` 来重试写库**。重新执行会产生新的 UUID，也可能再次调用外部工具。

`SessionManager` 总会传入预期位置。只有直接使用 `save_turn()` 写入相互独立、无需依据会话历史的记录时，才适合省略 `expected_position`。此时不同轮次按照拿到写锁的顺序整轮追加。每个线程使用独立连接。等待写锁超过 SQLite 超时时间仍可能抛出 `sqlite3.OperationalError`。

### 4.5 完整轮次能防止哪些数据丢失？

| 场景 | 最终保存在 SQLite 中的内容 |
| --- | --- |
| 模型或工具中途失败，异常传出 `with` | 之前提交的历史保留，本次 `with` 尚未保存的消息不会写库 |
| 写到本轮第 3 条时出错 | 本轮事务整体回滚，保留以前的完整轮次 |
| 数据库已提交，调用者没收到确认 | 原轮次已经存在，使用相同内容重复提交可安全返回 |
| 同一个 `with` 正常结束，依次提交两轮，第二轮写库失败 | 第一轮已提交，第二轮回滚 |
| 在退出 `with` 之前进程被终止 | 还留在内存的消息无法靠会话库恢复 |

项目入口每次 `run_from_config()` 都会单独打开一次会话。自行编排多次 `run()` 时，如果希望第一轮成功后立即持久化，就让每次提问各自使用一个 `with`。若第二轮在共享的 `with` 内抛出异常并传出，第一轮也还没开始写库。

原来的自动保存同样在任务结束后执行。两种方案都不能恢复执行到一半的工具步骤，也不能撤销工具已产生的外部副作用。需要断点恢复时，可以另行记录执行事件和工具执行状态，并让有副作用的工具支持幂等操作。

### 4.6 复杂度和吞吐量对比

旧方案的正常保存已能跳过历史。新方案移除了按对象缓存进度的状态，增加了轮次完整性校验、查重和唯一索引。两者都会做批量插入。主要收益是提交和重试的边界更明确。

在本地临时 SQLite 文件上做对照，每组预置 1,000 条消息，每轮新增 4 条。两版使用相同数据，交替运行，预热一次后取 7 组平均单轮耗时的中位数。仅测会话存储，不含模型调用和工具执行。

| 测试方式 | 旧方案 | 按轮提交 |
| --- | ---: | ---: |
| 复用连接，每组写 200 轮 | 0.242 ms/轮 | 0.303 ms/轮 |
| 每轮经 SessionManager 打开、加载、追加、保存和关闭，每组 60 轮 | 1.401 ms/轮 | 1.404 ms/轮 |

本次测量中单独写入变慢，完整会话流程耗时接近。结果会随磁盘、历史长度和并发情况变化，不能据此推断生产吞吐量。若长会话成为瓶颈，可先测量全量加载和模型输入构建的成本。

<a id="errors"></a>

## 5. 异常发生在哪里，决定哪些代码还能执行

下图从 SQLite 分支已经成功 `yield session` 开始，假设关闭连接本身成功。

```mermaid
flowchart TD
    Task["执行 with 代码块中的 run"] --> Error{"异常是否传出代码块？"}
    Error -->|是| Throw["在 yield 处重新抛出异常"]
    Throw --> Skip["跳过 save_turn，退出内层 with"]
    Skip --> FailClose["关闭连接"]
    FailClose --> Raise["调用者收到异常"]
    Error -->|否| Pending["暂存 run 返回的答案"]
    Pending --> Auto{"auto_save 开启？"}
    Auto -->|否| Close["关闭连接"]
    Auto -->|是| Saving["调用 store.save_turn"]
    Saving -->|提交成功| Close
    Saving -->|事务内写入出错| Rollback["回滚本批写入"]
    Rollback --> FailClose
    Close --> Send["调用者收到答案"]
```

### 5.1 模型报错，为什么会跳过保存？

如果 `model.decide()` 抛出异常，且异常一直传出 `with`，`@contextmanager` 就会通过生成器的 `throw()` 把异常送回暂停的 `yield session`。可以把它想成那一行突然抛出了同一个异常。后面的 `if not config.auto_save` 没有机会执行。离开内层 `with` 时，存储对象仍会关闭连接。

此时用户问题可能已经追加进内存，数据库里保留的是上一次成功保存的历史。跳过保存不会撤销已经执行过的外部工具操作。排查失败任务时，先确认工具有没有实际产生副作用。

### 5.2 保存报错，用户能拿到答案吗？

在当前入口里拿不到。即便 `run()` 已经生成答案，退出时的 `save_turn()` 仍然可能遇到写入错误或历史冲突。事务内出错会回滚本次写入，随后连接关闭，异常传给调用者。先解决冲突或存储错误，再决定如何继续任务。

### 5.3 捕获异常的位置为什么很重要？

下面两段是对照示意，假设 SQLite 已开启自动保存。

```python
# 做法一：让异常先离开 with，管理器能看见本次任务失败。
try:
    with sessions.open("study") as session:
        run("你好", model, {}, session=session)
except RuntimeError as exc:
    print("本轮失败", exc)
```

```python
# 做法二：在块内捕获后没有重新抛出，管理器会按正常退出处理。
with sessions.open("study") as session:
    try:
        run("你好", model, {}, session=session)
    except RuntimeError as exc:
        print("本轮失败", exc)
        # 如果只追加了 user，退出时轮次校验会抛出 ValueError，原来的异常信息容易被忽略。
```

若要在块内记录日志，同时保留失败语义，在 `except` 末尾加一行 `raise`。同理，把 `store.save_turn(...)` 放进无条件执行的 `finally` 会改变当前的保存规则。适合放进 `finally` 的是需要在成功和失败两条路径上都做的清理。

<a id="lab"></a>

## 6. 离线实验，亲眼看保存和关闭的先后顺序

把下面完整的代码保存为项目根目录下的 `session_lab.py`，在 `agent-harness` 目录执行。第 2 节的小实验也可以单独放到这个文件中运行。

```sh
# 从仓库根目录进入 Python 子项目
cd agent-harness
../.venv/bin/python session_lab.py
```

这里用 `Mock` 控制模型返回，用真实的 `run()`、`SessionManager` 和 SQLite 临时数据库执行两次任务。无需模型密钥，临时目录在实验结束后自动清理。项目中的存储包目录拼作 `sqllite`，导入时按实际目录名填写。

<!-- example: sqlite -->
```python
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_harness.config import SessionConfig
from agent_harness.contracts import Answer
from agent_harness.engine import run
from agent_harness.session import SessionManager
from agent_harness.session.sqllite import SQLiteSessionStore
from tests.sqlite_fixture import prepare_database


# 先记住真实方法，方便打印日志时仍然执行真实写入和关闭操作。
real_save = SQLiteSessionStore.save_turn
real_close = SQLiteSessionStore.close


def traced_save(self, *args, **kwargs):
    real_save(self, *args, **kwargs)
    print("保存完成")


def traced_close(self):
    real_close(self)
    print("连接已关闭")


def ask(sessions, fail):
    model = Mock()
    if fail:
        model.decide.side_effect = RuntimeError("模型失败")
    else:
        model.decide.return_value = Answer("你好！")

    with sessions.open("study") as session:
        print("进入 with，已有消息数", len(session.snapshot()))
        # run 会先追加 user，然后才调用 model.decide。
        return run("你好", model, {}, session=session)


with TemporaryDirectory() as folder:
    db = Path(folder) / "demo.sqlite3"
    prepare_database(db)  # 测试准备阶段先对临时库执行 sql/schema.sql
    config = SessionConfig(storage="sqlite", database=db, auto_save=True)
    sessions = SessionManager(config)

    # 只在这两个请求期间记录 save_turn 和 close 的实际完成顺序。
    with (
        patch.object(SQLiteSessionStore, "save_turn", traced_save),
        patch.object(SQLiteSessionStore, "close", traced_close),
    ):
        print("外层收到", ask(sessions, fail=False))
        try:
            ask(sessions, fail=True)
        except RuntimeError as exc:
            print("外层捕获", exc)

    # 用新连接读回数据，确认第二次失败时追加的 user 没有写入。
    with SQLiteSessionStore(db) as store:
        saved = store.load("study")
        assert saved is not None
        rows = [(m.role, m.text) for m in saved.snapshot()]
        print("库中最终记录", rows)
        assert rows == [("user", "你好"), ("assistant", "你好！")]
```

```text
进入 with，已有消息数 0
保存完成
连接已关闭
外层收到 你好！
进入 with，已有消息数 2
连接已关闭
外层捕获 模型失败
库中最终记录 [('user', '你好'), ('assistant', '你好！')]
```

第一次输出中，“保存完成”和“连接已关闭”都早于“外层收到”。第二次确认恢复了两条历史，模型失败后只有“连接已关闭”。最后用新连接查询，仍然只有两条消息。

### 6.1 动手改一行，先预测结果

每次从原始实验开始，只改一处。

| 修改 | 预期现象 | 原因 |
| --- | --- | --- |
| 把第二次的 `fail=True` 改成 `fail=False` | 打印两次“保存完成”，共四条消息，最后的两条消息断言会失败 | 两次问答都成功保存 |
| 把 `traced_save()` 里的 `real_save(self, *args, **kwargs)` 改成 `raise RuntimeError("模拟保存失败")` | 第一次请求就关闭连接并报错，看不到“外层收到” | 退出失败会中断原来准备进行的返回。这个改动只模拟保存入口报错 |
| 把 `ask()` 里 `run(...)` 的 `session=session` 删除 | 两次都没有新增消息可供保存，最终读取不到会话，`assert saved is not None` 会失败 | 引擎使用了另一个临时会话 |

### 6.2 在 IDE 里怎么跟断点？

1. 在 [manager.py](../src/agent_harness/session/manager.py) 的 `yield session` 停住，查看 `session.session_id` 和 `len(session.snapshot())`。
2. 在 [engine.py](../src/agent_harness/engine.py) 的 `history.append(Message("user", prompt, turn_id=turn_id))` 停住，查看 `turn_id` 和 `history is session`，再单步执行一行观察消息数。
3. 在 `return decision.text` 停住，观察本轮问题和答案都已经在内存里。
4. 继续运行到 `manager.py` 的 `additions = session.snapshot(start)`，再进入 [store.py](../src/agent_harness/session/sqllite/store.py) 的 `save_turn()`。查看 `turn_id`、`expected_position` 和 `messages`。
5. 在 `SQLiteSessionStore.__exit__()` 查看 `exc_type`。第一次是 `None`，第二次模型失败时是 `RuntimeError`。第二次会跳过第 3、4 步。

### 6.3 运行项目里的回归测试

```sh
../.venv/bin/python -m unittest discover -s tests/session -t . -p 'test_*store.py' -v
../.venv/bin/python -m unittest tests.session.test_session_manager -v
```

优先阅读 [test_session_manager.py](../tests/session/test_session_manager.py) 的 `test_disabled_save_and_exceptions_preserve_last_success`，它验证关闭自动保存和异常退出都能保留上次成功的记录。再看 [test_turn_store.py](../tests/session/sqllite/test_turn_store.py)，里面用真实的两个线程、独立连接和触发器验证并发、重复提交及回滚重试。

<a id="review"></a>

## 7. 复习自测

<details>
<summary>1. 把 as session 改成 as chat 后，调用 run 时应该怎么传？</summary>

写 `run(prompt, model, tools, session=chat)`。左边的 `session` 是形参名，右边的 `chat` 是当前代码块拿到的会话对象。

</details>

<details>
<summary>2. 只执行 manager = sessions.open("study") 会立即读取数据库吗？</summary>

不会。进入 `with manager as session` 时，生成器才开始检查配置，并根据分支决定是否打开数据库。

</details>

<details>
<summary>3. open() 有三处 yield，为什么不会交出三次会话？</summary>

它们在不同路径上。前两个分支各自在恢复后立即 `return`，一次成功进入只执行一处 `yield`。

</details>

<details>
<summary>4. new("study") 连续调用两次能接着上一次对话吗？</summary>

两次创建的是独立的内存会话。要继续对话，应先成功保存，再用同一个数据库和 ID 调用 `sessions.open("study")`。

</details>

<details>
<summary>5. 为什么模型调用失败后，连接关了，记录却没有保存？</summary>

异常从 `yield` 处传出，跳过了后面的保存语句。内层 `with` 在退出时仍会调用存储对象的 `__exit__()` 关闭连接。

</details>

**记住 SQLite 自动保存成功时的顺序。** 进入 `with` → 加载或新建会话 → `yield` 交给引擎 → 引擎追加消息并算出答案 → 恢复生成器 → 保存 → 关闭连接 → 调用者收到答案。
