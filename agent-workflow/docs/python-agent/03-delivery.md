# 第三天 · 用户点继续，Agent 如何避免重复创建 PR

[四天计划](../python-agent-plan.md) · [上一天，任务恢复](02-workflow.md) · [下一天，验收与评测](04-evaluation.md)

**进度**　10、11 已接通，08、09 待补。已有[手动重试](../../tests/api/test_manual_retry.py)与[时间线分页](../../../agent-workflow-web/src/data.ts)，下一次练习重点是工作区归属冲突、乱序和重复事件。

**现场题**　DISK-17 的候选 v1 已通过独立验收并获得自动授权。程序创建草稿时断开连接，下一轮 Worker 恢复任务。哪些检查必须先完成？如何证明恢复没有重复写入？下文的“点击继续”作为恢复入口的扩展练习。

今天用 Python 的函数、字典、临时目录和 Mock 模拟调用方、接口与 Git 服务。保留前端关心的确认、重复点击、过期状态和刷新行为。无需先搭建 HTTP 服务或前端项目。

| 时间 | 练习 | 完成标志 |
| --- | --- | --- |
| 45 分钟 | 08 画恢复请求和各种拒绝路径 | 预检失败时 Worker 启动次数为 0 |
| 75 分钟 | 09 用事件序列重建页面状态 | 乱序、漏号和重复事件可解释 |
| 70 分钟 | 10 约束工作区和工具 | 模型无法扩大操作范围 |
| 65 分钟 | 11 模拟远端写入与核对 | 超时后仍只有一份草稿 |
| 45 分钟 | 按时间顺序讲一次故障 | 能回答数据库、工作区和远端各自的事实 |

## 08 · 先确认恢复，再决定是否启动

拟新增 `workflow/domain/recovery.py`。从 `resume(request, workspace, store)` 开始。先用 dataclass 表示请求和结果。下列 HTTP 状态码只是将来对接页面时可用的约定，现阶段断言 Python 返回值即可。

```mermaid
sequenceDiagram
    participant U as 调用方
    participant R as 恢复入口
    participant DB as 工作流存储
    participant G as 模拟 Git 服务
    U->>R: 预览 run-17 当前进度
    R->>DB: 读取候选版本、行版本、未确认操作
    R-->>U: 返回恢复计划和风险
    U->>R: 确认恢复，携带版本和请求 ID
    R->>DB: 检查权限、工作区和版本，条件领取
    alt 归属不符或版本已变
        R-->>U: 409，显示原因，未启动执行器
    else 已有未确认的交付
        R->>G: 按 operation_id 和目标查询
        G-->>R: 返回匹配草稿或未知结果
        R->>DB: 保存核对结果
        R-->>U: 返回现有编号或暂停原因
    else 可恢复普通步骤
        R->>DB: 提交恢复事件
        R-->>U: 202，返回任务标识
    end
```

| 输入 | 期望 | 必须额外断言 |
| --- | --- | --- |
| 用户只预览，随后取消 | 返回原状态 | 没有领取、建草稿或删除文件 |
| 必需参数缺失 | 400 | 未启动 Worker |
| 当前用户看不到该任务 | 404 | 不返回其他人的工作区路径 |
| `expected_version` 过期，或工作区仍有活动执行者 | 409，给出可操作的原因 | 没有覆盖用户文件，没有新执行器 |
| 有效确认，普通步骤满足恢复条件 | 202 | 只产生一条恢复事件。重复相同请求 ID 返回相同结果 |
| 已存在未确认写入 | 转到题 11 | `create_draft` 和 `model.decide` 调用次数均为 0 |

**两种确认要分清。** “继续恢复 run-17”只授权恢复。批准创建草稿还要绑定仓库、目标分支和候选版本。v1 的批准不能用于 v2。重新执行时从可信的任务记录加载工作区，不能直接接受请求里的任意本机路径。

## 09 · 让调用方正确显示进度

在 `workflow/domain/recovery.py` 设计 `apply_event(view, event)`。先用普通的 `list[dict]` 模拟轮询或重连，不需要实现 SSE 服务。给每个任务维护单调递增的 `seq` 和最后确认的游标。用 `(run_id, seq)` 去重，显示文本可以重复。

| 收到的事件 | 应采取的操作 | 当前游标 |
| --- | --- | --- |
| `run-17 / 1 / PATCH_READY` | 显示已生成 v1 | 1 |
| `run-17 / 1 / PATCH_READY` | 检查内容一致，忽略重复 | 1 |
| `run-17 / 3 / APPROVED` | 发现缺 2，暂停应用 3，申请补拉 | 1 |
| `run-99 / 2 / CANCELLED` | 对当前页面无效 | 1 |
| `run-17 / 2 / VERIFIED` | 应用 2，再应用缓存的 3 | 3 |
| `run-17 / 4 / WRITE_UNCERTAIN` | 显示正在核对，禁止盲目重试 | 4 |

自己再加一条同序号、内容不同的事件，要求重新读取权威快照。切换任务时清空旧页面缓存。把这些输入放在拟新增的 `tests/workflow/test_workflow_recovery.py` 中，同时检查更新次数、游标和最终展示状态。真实恢复还要能从持久事件记录补拉，第一版可以用固定事件列表模拟。

## 10 · 模型可以查看什么，哪些动作必须由程序控制

从 [ToolRegistry.register](../../../local-harness/src/agent_harness/tools/registry.py) 跟到 [engine.run](../../../local-harness/src/agent_harness/engine.py)。把[回放](replay.md)里的两个本地函数换成你写的 `tools/workspace.py`。先支持一个虚拟文件，随后在 `TemporaryDirectory` 中建立只含练习文件的工作区。

| 阶段 | 允许的操作 | 明确拒绝 |
| --- | --- | --- |
| 定位 | `read_rule()` 只读指定规则 | 路径越界、读取环境文件、跨工作区 |
| 提出候选 | `propose_patch(op)` 只接受限定的比较符 | 任意命令、修改验收条件、覆盖原版 |
| 验收 | 由独立验收函数读取指定的候选 | 把模型回答或工具输出当作通过证明 |
| 交付 | 由交付服务在批准后请求草稿 | 由模型直接提交、推送、合并或发布 |

**练习方法**　每次任务创建独立的注册表，给适配器传递它的描述，给 `run` 传递同一张表的函数。默认 [bootstrap](../../../local-harness/src/agent_harness/tools/bootstrap.py) 只注册磁盘查询，不要为了练习把草稿写入能力注册成全局工具。权限检查还要在实际执行入口进行。

**写测试时观察副作用**　提供伪造的文件名、额外参数、指向目录外的符号链接和越权的 `merge_pr`。验证拒绝发生在文件写入之前，并核对原文件与目录外文件都未变化。路径解析本身无法隔离任意生成代码。当前练习只操作固定数据，真实构建和测试需要独立受限的执行环境。

## 11 · 创建超时后，先查哪一条记录

拟新增 `delivery.py`。把“请求创建”和“查询核对”分成 `create_draft(intent)`、`lookup(intent)`。就算二者都发生超时，处理方式也不同。写请求可能已成功。只读查询可以在预算内再次发起。

**先把待执行的动作写清楚。** 给操作分配 `operation_id=run-17/draft/v1`，保存仓库、来源分支、目标分支、候选版本、审批引用和状态。真实系统使用候选提交 SHA，练习用 v1 代表不可变版本。只允许携带当前有效票据的执行者从待发送状态进入发送中。提交本地事务后再调用外部接口。

| 发现的事实 | 下一步 | 本次能否再创建 |
| --- | --- | --- |
| 找到唯一匹配的草稿，版本、仓库、来源和目标都匹配 | 记录原编号，`REMOTE_CONFIRMED → READY` | 否 |
| 候选变成 v2，或出现多份匹配 | `BLOCKED`，保留差异交给人核查 | 否 |
| 查询超时、没有读取权限、短期内可能不可见 | 保留 `UNKNOWN`，有界核对，耗尽后转人工 | 否 |
| 有权威证据证明从未写入 | 再检查同一操作的执行权、审批和幂等条件 | 满足条件才允许。基础练习统一暂停 |

**最容易漏掉的时刻**　请求已经发出，写回 `UNKNOWN` 之前进程就被杀掉。接管者看到遗留的“发送中”记录也要先核对。若只处理捕获到的 `TimeoutError`，重启分支仍可能重复创建。

### 现在就能跑的模拟对照

以下脚本给同一个故障安排两种处理方式。模拟远端故意不去重。`create` 的调用计数和远端实际条数必须同时看。

```sh
../.venv/bin/python -B - <<'PY'
from unittest.mock import Mock

def experiment(replay_write):
    drafts = []
    def create(operation, head):
        # 第一次请求已经产生了结果，响应却没有回来。
        drafts.append((operation, head, len(drafts) + 1))
        if len(drafts) == 1:
            raise TimeoutError("模拟响应丢失")
        return drafts[-1]

    write = Mock(side_effect=create)
    key = ("run-17/draft/v1", "v1")
    try:
        write(*key)
    except TimeoutError:
        if replay_write:
            write(*key)
        else:
            matches = [row for row in drafts if row[:2] == key]
            assert len(matches) == 1 and matches[0][2] == 1
    return write.call_count, len(drafts)

blind, checked = experiment(True), experiment(False)
print("重发写请求", blind, "先核对", checked)
assert blind == (2, 2) and checked == (1, 1)
PY
```

这是单进程的对照实验。把它升级为 `tests/workflow/test_workflow_delivery.py` 时，使用两份独立状态模拟工作流数据库和远端。异常后关闭本地连接，丢弃运行器，再用同一 `run_id` 恢复。不要让“远端”跟本地事务一起回滚。

**面试时的验收标准**　在 t=5 超时、t=31 接管、t=40 旧 Worker 苏醒的整个过程中，`create_draft` 只调用一次，原草稿仍是 v1，过期票据更新 0 行，没有额外模型调用。若远端没有幂等能力也无法确认结果，安全做法是暂停。不要承诺所有外部服务都能恰好执行一次。

[下一天，独立验收与完整编排](04-evaluation.md)
