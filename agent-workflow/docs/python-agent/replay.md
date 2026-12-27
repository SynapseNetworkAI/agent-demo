# 先跑一遍 DISK-17，再手写工作流

[四天计划](../python-agent-plan.md) · [读懂每一步](01-runtime.md) · [开始写状态机](02-workflow.md#task05)

**预计 20 分钟。** 先不写任何模块。下面是一段可复制的离线实验，用真实的 `engine.run()`、工具注册表、会话管理、上下文策略和 SQLite，串起一次代码修复练习。最后用字典演示外层验收、批准和超时核对。

| 实际运行 | 实验替身 |
| --- | --- |
| 工具查找、JSON 参数解析、消息配对、预算分支、增量摘要、SQLite 关闭与重开 | 模型按给定顺序返回决策，计量器按条计数，练习文件用运算符表示，审批和 Git 服务用固定数据表示 |

真实项目尚未实现可恢复工作流。字典只在本进程有效，后面三天要把这些暂存数据变成可恢复的记录。这里没有真实修改文件、调用模型或创建 PR。

## 先猜四个数字

第一次提问，模型先读规则，再提出改动，最后给答案。第二次提问，只问改了什么。每次 `decide()` 能看到几条消息？第一次提问结束时 SQLite 有几条？第二次提问时谁触发摘要？

从 `agent-workflow/` 目录执行整段命令。脚本使用 [prepare_session_database](../../tests/config_fixture.py) 在临时目录预先执行项目建表脚本。`replace()` 仅生成临时配置对象，不写入 TOML。需已按[准备步骤](../python-agent-plan.md)安装依赖。

```sh
PYTHONPATH=src ../.venv/bin/python -B - <<'PY'
from contextlib import closing
from dataclasses import replace
from operator import le, lt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
import sqlite3

from agent_harness.config import load_settings
from agent_harness.context import ContextManager
from agent_harness.contracts import Answer, Call, Model
from agent_harness.engine import run
from agent_harness.session import SessionManager
from agent_harness.session.summary_store import SummaryStore
from agent_harness.tools.registry import ToolRegistry
from tests.config_fixture import prepare_session_database

# 1. 练习仓库只允许提交候选规则。模型没有发 PR 的权限。
versions = {"v0": "<="}

def read_rule():
    return f"disk_alert.py: free_gib {versions['v0']} 20"

def propose_patch(op):
    if op not in ("<", "<="):
        raise ValueError("只允许比较运算符")
    if "v1" in versions:
        raise ValueError("v1 已存在，不能覆盖已提交的候选")
    versions["v1"] = op
    return "候选 v1 已记录，等待独立验收"

registry = ToolRegistry()
registry.register("read_rule", read_rule, description="读取告警规则",
                  parameters={"type": "object", "properties": {}, "additionalProperties": False})
registry.register("propose_patch", propose_patch, description="提交候选比较符",
                  parameters={"type": "object", "required": ["op"],
                              "properties": {"op": {"type": "string", "enum": ["<", "<="]}},
                              "additionalProperties": False})

# 2. 固定模型的四次决定。真正的工具函数由项目里的 run() 调用。
model = Mock(spec=Model)
model.request_tools.return_value = list(registry.schemas())
model.meter = Mock()
model.meter.count.side_effect = len          # 每条消息计 1 个教学单位
model.meter.count_payload.side_effect = len  # 两个工具定义合计 2 个教学单位
model.decide.side_effect = [
    Call("read-1", "read_rule", "{}"),
    Call("patch-1", "propose_patch", '{"op":"<"}'),
    Answer("已提出 v1，待验证。"),
    Answer("v1 将 <= 改为 <，等于 20 GiB 时不告警。"),
]
model.generate_text.return_value = "DISK-17 提出 v1，将 <= 改为 <，尚未验收。"

with TemporaryDirectory() as directory:
    path = Path(directory) / "lab.sqlite3"
    prepare_session_database(path)
    base = load_settings()
    cfg = replace(
        base,
        model=replace(base.model, context_window=100, max_tokens=10),
        context=replace(base.context, strategy="summary", threshold_ratio=0.08,
                        retain_ratio=0.02, summary_cap=3),
        session=replace(base.session, storage="sqlite", database=path, auto_save=True),
    )
    sid = "study-17"
    sessions = SessionManager(cfg.session)

    # 3. 两次 with 分别提交。第二次打开时能读取第一轮完整的 6 条消息。
    for prompt in ("DISK-17，修复剩余 20 GiB 时的误报。", "v1 改了什么？"):
        with sessions.open(sid) as session, ContextManager.open(model, cfg) as manager:
            print(run(prompt, model, registry.tools(), max_steps=3,
                      session=session, context_manager=manager))

    views = [call.args[0] for call in model.decide.call_args_list]
    sizes = [len(view) for view in views]
    assert sizes == [1, 3, 5, 2]
    assert views[1][-1].text == "disk_alert.py: free_gib <= 20"
    assert views[2][-1].call_id == "patch-1"
    assert views[3][0].text.endswith(model.generate_text.return_value)
    model.generate_text.assert_called_once()

    # 4. 验证原文和摘要独立存储。当前问题与回答并没有写进旧摘要。
    with sessions.open(sid) as session:
        history = session.snapshot()
    assert len(history) == 8
    assert [m.role for m in history[:6]] == [
        "user", "assistant", "tool", "assistant", "tool", "assistant"]
    assert history[1].call_id == history[2].call_id == "read-1"
    assert history[3].call_id == history[4].call_id == "patch-1"
    assert history[0].turn_id != history[6].turn_id
    with closing(sqlite3.connect(path)) as db:
        cp = SummaryStore(db, f"{cfg.model.identity}:summary-v1").load(sid)
        assert (cp.stop, cp.version) == (6, 1)
    print("回放", sizes, "原文", len(history), "摘要覆盖", cp.stop)

    # 5. 以下是外层工作流的预期行为。只通过白名单函数运行候选逻辑。
    #    测试预期独立给出，禁止直接执行模型返回的源代码。
    cases = [(19, True), (20, False), (21, False)]
    def failures(version):
        compare = {"<=": le, "<": lt}[versions[version]]
        return [free for free, want in cases if compare(free, 20) != want]

    assert failures("v0") == [20]
    assert failures("v1") == []
    approved_version = "v1"  # 固定的模拟审批输入，不能从 Answer 提取授权
    assert approved_version == "v1" and not failures(approved_version)

    # 6. 模拟服务端已成功写入，但响应丢失。先查询原操作，绝不再发第二次创建。
    remote = []
    operation_id = "run-17/draft/v1"
    try:
        remote.append((operation_id, "v1", "draft-17"))
        raise TimeoutError("模拟响应丢失")
    except TimeoutError:
        matches = [pr for pr in remote if pr[:2] == (operation_id, approved_version)]
    assert len(remote) == len(matches) == 1
    print("模拟验收", len(cases), "项通过，核对到", matches[0][2], "创建次数", len(remote))
PY
```

### 检查结果

引擎会额外打印消息数量和随机的 `turn_id`。请核对最后两行。

```text
回放 [1, 3, 5, 2] 原文 8 摘要覆盖 6
模拟验收 3 项通过，核对到 draft-17 创建次数 1
```

第一轮决策之前分别有 1、3、5 条消息，加工具后最多占 7 个单位。第二次提问加入后有 7 条消息，加工具共 9，达到阈值 8。唯一已完成轮次有 6 条，保留目标只有 2，整轮被移入摘要。模型看到“摘要 + 当前问题”，回答之后数据库原文才变成 8 条。`generate_text()` 是单独的摘要请求，未算入四次 `decide()`。

### 一次只改变一个条件

| 在复制的实验里修改 | 先预测，再观察 |
| --- | --- |
| 把 `max_steps=3` 改为 `2` | 第二步拒绝执行 `propose_patch`，抛出步数异常。v1 不会生成 |
| 把 `threshold_ratio=0.08` 改为 `0.10` | 9 小于 10，第四次收到 7 条，摘要调用为 0，原断言会失败。先打印 `sizes`，再推算原因 |
| 把候选参数 `{"op":"<"}` 改成 `{"op":"<="}` | 模型仍会说改好了。`failures("v1")` 返回 `[20]`，独立验收拒绝交付 |
| 把远端记录中的版本改成 `"v2"` | 按操作和版本匹配得到 0 条，最后的断言失败。恢复程序应保留证据并暂停 |

`assert` 在这里只用于离线自检。实际审批和权限判断要写成明确的业务分支。回放只演示给定决策下的程序行为，不能用来估计模型能力、真实 Token、外部服务幂等性或线上成功率。

[下一步，手写外层状态机](02-workflow.md#task05)
