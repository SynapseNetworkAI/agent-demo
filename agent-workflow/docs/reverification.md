# 修好验收环境后，怎样只重验原提交

[自动交付](automated-development.md) · [FastAPI 契约](fastapi-workflow.md) · [看板交互](../../agent-workflow-web/docs/features.md)

开发 Agent 提交代码，测试 Agent 提交用例，独立验收器在隔离目录运行用例。**判断修复对象之前，先确认用例有没有真正运行。** 如果 Python 连测试模块都没加载，修复对象可能是验收器的导入路径。让开发 Agent 再改一次加法逻辑，无法证明加法是否正确。

## AG-3 为什么看到了旧目录

任务指定的 PR 目标是 `codex/test02`。首次开发时 [WorkspaceManager](../src/agent_workflow/adapters/workspace.py) 固定了当时的基线。后续每一步从 Git 缓存按 SHA 取出独立副本。看板所用服务的源码版本、开发者本机分支和任务正在验收的代码可以不同。

| 任务依据 | 对应版本 |
| --- | --- |
| 首次固定的目标分支基线 | `4bd6cab2c90dfa2fe6a6d0f73f9dd521e2222975` |
| 开发提交 | `e7dfb26234a75ee966618187d916bf86efe8884a` |
| 加入测试后的原候选 | `b816eeb6668e4a7647737d90bda33c4a4b84193c` |

候选中的包位于 `agent-core/src/agent_core`。旧验收器把仓库根和测试顶层分别加上 `src`，缺少中间的 `agent-core/src`。六个模块加载失败，`unittest` 用 `_FailedTest` 代替未加载的模块。旧逻辑把这些占位符当成业务失败，安排了一次修复。修复步骤没有产生新提交，于是看板最后显示“未生成可验收的代码提交”。根因留在上一份报告里。

## P0 · 找到正确的 Python 项目并分类

[TestVerifier.verify](../src/agent_workflow/adapters/verification.py) 固定验收候选 SHA，通过基线与候选的 Git 差异确定新增测试文件。在独立检出目录中运行 Worker 自己的[标准库入口](../src/agent_workflow/adapters/unittest_runner.py)。候选仓库不能指定验收命令。此流程不安装依赖，依赖需要提前放在受信任的解释器环境或容器镜像中。

```mermaid
flowchart TD
    C["按 candidate_sha 检出只读副本"] --> P["按测试文件向上找最近的 pyproject.toml"]
    P --> G["仓库根为上界，按子项目分组"]
    G --> I["设置子项目 src 和项目根，独立计算测试模块顶层"]
    I --> U["运行 unittest，排除跳过用例和加载占位符"]
    U --> M{"有加载错误、环境异常或无效报告？"}
    M -->|有| N["INCONCLUSIVE · 原 VERIFY 退避重验"]
    M -->|无| A{"有断言失败或已识别的程序错误？"}
    A -->|有| F["FAIL · 按剩余次数修复或停止"]
    A -->|无| T{"实际运行了新增测试？"}
    T -->|否| N
    T -->|是| Y["PASS · 保存绑定 SHA 的报告并登记交付"]
    N -->|次数耗尽| B["BLOCKED · 修好环境后可申请重验"]
```

1. **分别计算两种目录。** 对 `agent-core/tests/test_calculator.py`，向上找到 `agent-core/pyproject.toml` 后，将 `agent-core/src` 和 `agent-core` 加入导入路径。`tests/__init__.py` 只影响测试的导入名。没有这个文件也能导入 `agent_core`。未找到子项目标记时保留仓库根及根下 `src` 作为回退。
2. **防止同名包串用。** 切换子项目时，移除上一组从候选源码导入的模块，重新构建搜索路径。这个隔离针对 Python 导入缓存，测试进程仍由系统沙箱或容器约束。
3. **核对结果。** 将退出码、总执行数、来自新增 `test_*.py` 文件的执行数、失败项和环境异常一起检查。断言失败或已识别的程序错误（例如用例触发除零）进入 `FAIL`。导入失败、沙箱不可用、超时、无法解析的结果或无法确认的异常进入 `INCONCLUSIVE`。混合失败先解决环境问题。全跳过或零新增用例不能通过。
4. **保留诊断。** 详情展示测试名、异常类型与缺失模块。旧版加载错误可从同一任务、同一报告、同一候选的本地证据提取缺失模块。证据缺失时显示通用提示。原始输出仅供本机排查，不随详情返回。

## P1 · 原候选重验如何流转

| 情况 | 动作 | 对 Agent 的影响 |
| --- | --- | --- |
| 执行失败且核实能安全重做 | `RETRY` 重新排队原 `EXECUTE` | 可能再次调用 Agent |
| 验收环境暂时异常 | 原 `VERIFY` 设置 `next_retry_at`，默认最多领取 3 次 | 不调用 Agent，不扣 `retries_left` |
| 环境修好，已停止的任务符合重验条件 | `REVERIFY` 新建 `verify-N`，保留原 SHA、步骤和报告 | 仅排队验收，修复次数保持不变 |
| 新报告确认业务失败 | 有修复次数时新建 `REPAIR`，否则停止 | 只有另行安排的修复步骤才调用 Agent |
| 已登记交付，远端结果未知 | `RECONCILE` 核对原操作 | 不重复创建 PR |

```mermaid
sequenceDiagram
    participant UI as 任务详情
    participant API as FastAPI
    participant DB as SQLite
    participant W as Worker
    participant GH as GitHub
    UI->>API: GET 详情，读取基线、候选、报告和允许的动作
    UI->>API: 确认重验，绑定请求号、版本、候选 SHA、报告号
    API->>DB: BEGIN IMMEDIATE，复核身份、版本、证据、活动步骤和交付记录
    alt 相同命令重放
        DB-->>API: 返回原受理版本
    else 版本或候选变化，或不再允许
        DB-->>API: 拒绝并回滚，返回冲突
    else 可重验
        DB-->>API: BLOCKED 转 VERIFYING，追加 VERIFY 和事件，提交
        API-->>UI: 202，刷新同一张卡
        W->>DB: claim 后重读候选，启动续租
        W->>W: 在新副本验收原 SHA
        W->>DB: finish 复核票据并写新报告
        opt 通过且基线未移动，取得交付资格
            W->>GH: 推送同一 SHA，创建草稿 PR
            GH-->>W: 回读操作标记、分支与 SHA
            W->>DB: 回执一致，交付 CONFIRMED，任务 READY
        end
    end
```

### 为什么不把失败步骤直接改成 PENDING

AG-3 的末步是 `execute-3`。重排它会再发一次修复请求。重验只增加 `verify-2`，旧的失败记录原样保留。手动重验还会获得新验收步骤自己的有限尝试次数，避免沿用已耗尽的旧步骤代次。

[资格判断](../src/agent_workflow/workflow/domain/verification.py) 要求任务已受阻、没有待处理或运行中的工作、没有授权或交付操作、当前候选和报告一致。最新失败的验收步骤必须有证据不足的报告，或旧报告所有失败项都是加载占位符。对 AG-3 这类旧流程，若最后一步是修复，还要核实同一代次的执行回执已完成、轮次相符且没有新提交。遇到未知结果、真实断言失败或不同的 SHA，不开放此入口。

[重验事务](../src/agent_workflow/workflow/persistence/sqlite_tasks.py) 将相同命令绑定到事件 ID。超时后重发相同请求会读到首次受理版本。不同请求并发提交时，只有一个能从原版本转入验收。重验不重置业务修复次数，不复用旧报告授权。只有[完成事务](../src/agent_workflow/workflow/persistence/completion.py)收到有效的通过报告，才会同时创建自动授权和唯一交付操作。

### 复盘和自测

AG-3 本次从版本 9 的 `BLOCKED` 进入 `VERIFYING`。`verify-2` 在原提交上通过 54 项测试，其中 8 项来自新增测试文件。`deliver-1` 发布原候选到 `agent/3-3342f86b`，以 `codex/test02` 为目标创建[草稿 PR #3](https://github.com/SynapseNetworkAI/agent-demo/pull/3)。最终版本 14，状态 `READY`。前后均为 3 条执行尝试、23 条模型调用和 514,896 Token。旧失败报告仍可在任务详情中展开。

在仓库根目录运行以下回归。它们使用临时工作区和测试库，不会再次发布 AG-3。

```sh
(cd agent-workflow && ../.venv/bin/python -B -m unittest tests.workflow.test_verification tests.api.test_reverify tests.workflow.test_automated_delivery -v)
(cd agent-workflow-web && npm run test:e2e -- --grep 重验)
```
