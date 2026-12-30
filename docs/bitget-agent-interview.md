# Bitget 高级 AI Agent 工程师面试准备｜研发自动化方向

[原版 16 节](#part1) · [现场演示](#s12) · [20 题详解](#part2) · [测试复现](#tests)

**建议先排练一条完整的失败路径。** 用第 12 题讲 PR 响应丢失，接第 11 题讲旧 Worker 失租，再用第 15 题说明远端提交核对。面试官追问模型能力时，回到第 2、4、5 题。

本文保留上次面试准备原文。第一部分的 SQL、状态示意和演示工单用于讲解，真实实现以第二部分引用的文件为准。示例中的 GitHub 故障由测试模拟。简历及 Growing 链接指向本机，公开分享前请检查个人信息和内部业务描述。

第二部分根据本地工作树整理，基于 `bd39a50`，包含当时未提交的计费功能。引用行号可能随修改移动，示例代码摘自对应文件，统一去掉公共缩进。

<a id="part1"></a>

## 第一部分｜完整面试准备

- [一、先分析 Bitget 到底想招聘什么样的人](#s1)
- [二、你的简历与岗位匹配度分析](#s2)
- [三、面试应该重点介绍哪几个项目？](#s3)
- [四、面试自我介绍，建议直接这样说](#s4)
- [五、第一主讲项目：Agent Workflow 研发自动化交付平台](#s5)
- [六、这个项目最应该深入讲的七个核心技术问题](#s6)
- [七、第二主讲项目：自研 Agent Harness](#s7)
- [八、第三个项目：Growing 应该讲什么？](#s8)
- [九、CoinW 应该讲什么？](#s9)
- [十、你以前的百万 DAU 项目也必须准备](#s10)
- [十一、你当前最需要补齐的项目：Agent Evaluation](#s11)
- [十二、现场面试应该如何演示？](#s12)
- [十三、我预测面试官最可能追问的 20 个技术问题](#s13)
- [十四、你现在的简历有一个明显的问题](#s14)
- [十五、如果距离面试还有 5 天，我建议这样安排](#s15)
- [十六、最后，我对你这次面试的判断](#s16)

我仔细阅读了 [Bitget 高级 AI Agent 工程师（研发自动化方向）岗位原文](https://openfrom.app/jobs/7375-ai-agent-senior-ai-agent-engineer-r-and-d-automation-bitget)、你的[个人简历](/Users/cliff/Desktop/简历/郝晨成-AI方向优化版.docx)，以及你目前的 Agent Demo 和 Growing 工程。

**针对这个具体岗位，我会调整之前的建议。主讲 Agent Workflow，深入讲 Agent Harness，Growing 作为架构能力补充，CoinW 和过去 9 年 Java 工作经历作为生产工程能力的证明。**

这个岗位与你现在正在做的项目有很高的契合度，尤其是你最近实现的自动开发、独立验收、失败恢复和 GitHub PR 交付。

---

<a id="s1"></a>

### 一、先分析 Bitget 到底想招聘什么样的人

从岗位描述来看，他们希望招聘一个能够独立建设 **AI 驱动的软件研发交付平台** 的工程师。

最终要实现的产品大致是这样的：

```mermaid
flowchart TD
    U["研发人员 / 产品经理"] --> REQ["提交需求或 Issue"]

    REQ --> P["AI 研发交付平台"]

    P --> A["分析真实代码仓库"]
    A --> B["检索上下文与任务拆解"]
    B --> C["Agent 修改前后端代码"]
    C --> D["生成和执行自动化测试"]
    D --> E["独立验收"]

    E -->|失败且可修复| C
    E -->|无法验证| H["人工介入"]
    E -->|通过| PR["创建可审核的 PR"]

    PR --> R["代码审查及验证记录"]

    P -.-> T["链路追踪与日志"]
    P -.-> M["Agent 效果评测"]
    P -.-> G["版本回归与成本统计"]

    style P fill:#dbeafe,stroke:#2563eb
    style E fill:#dcfce7,stroke:#16a34a
    style H fill:#fee2e2,stroke:#dc2626
    style M fill:#fef3c7,stroke:#d97706
```

你会发现，这个架构与你当前的 `agent-demo` 项目非常接近。

#### 1.1 岗位能力拆解

下面是我根据 JD 推测的面试考察权重，并非 Bitget 官方评分标准。

| 能力方向 | 建议准备权重 | 面试官关注的问题 |
|---|---:|---|
| Coding Agent 执行引擎 | 25% | 如何让 Agent 理解仓库并修改代码 |
| 研发自动化交付平台 | 20% | 如何从需求走到 PR |
| Java 后端及系统可靠性 | 20% | 并发、事务、幂等、一致性 |
| Agent 评测与回归 | 15% | 如何证明 Agent 越来越好 |
| 安全隔离与可观测性 | 10% | 如何控制权限、定位异常 |
| 全栈开发与生产交付 | 10% | React、TypeScript、CI/CD、灰度回滚 |

JD 还特别强调了：

- 能够审核 AI 生成的代码。
- 能够通过外部证据判断任务完成情况。
- 面对模糊需求、权限不足、无法验证的结果，能够明确报告并交给人工处理。
- 日常使用 AI 编程助手不能直接等同于 Agent 开发经验。

这些都应该体现在你的项目介绍中。[岗位完整要求](https://openfrom.app/jobs/7375-ai-agent-senior-ai-agent-engineer-r-and-d-automation-bitget)

---

<a id="s2"></a>

### 二、你的简历与岗位匹配度分析

结合你提供的实际简历和工程，我会这样评价。

| Bitget 岗位要求 | 你的实际经历 | 匹配程度 |
|---|---|---|
| 本科及以上 | 重庆工商大学本科 | 🟢 高 |
| 扎实的 Java 后端开发 | 9 年 Java 后端开发 | 🟢 高 |
| Spring Boot、关系数据库 | 多年微服务及业务系统建设 | 🟢 高 |
| 并发、幂等、事务、一致性 | CoinW 佣金结算、Agent Worker 调度 | 🟢 高 |
| 真实 LLM Tool Calling | CoinW 对话式 Agent | 🟢 高 |
| Agent 执行框架 | 自研 Agent Harness | 🟢 高 |
| Coding Agent 自动化交付 | Agent Workflow | 🟢 高 |
| 工作流编排 | Growing、Agent Workflow | 🟢 高 |
| Git、自动测试、PR | Agent Workflow、Synapse Network | 🟢 高 |
| React、TypeScript | Agent Workflow Web、Growing Dashboard | 🟡 需要证明独立开发深度 |
| 执行隔离、权限管理 | 隔离工作区、测试沙箱、工具权限 | 🟡 有实践，需讲清边界 |
| 上下文检索和管理 | Context Manager、Token Meter | 🟡 管理有实践，仓库检索可加强 |
| Agent 评测和回归 | 已有设计及工程测试基础 | 🟡 需要补齐真实评测数据 |
| 可观测性和链路追踪 | 工作流记录、会话消息、执行证据 | 🟡 需要补齐完整统计 |
| 复杂系统重构 | 百万级 DAU 平台重构 | 🟢 高 |
| 灰度发布及生产治理 | Jenkins、Consul、无损发布 | 🟢 高 |

**你的技术背景很适合这个职位。目前最大的风险是简历中的 Agent 工程实践描述没有充分体现你最新项目的完成度。**

---

<a id="s3"></a>

### 三、面试应该重点介绍哪几个项目？

我建议按照下面的比例分配。

| 项目 | 介绍占比 | 核心目的 |
|---|---:|---|
| **Agent Workflow + Agent Workflow Web** | **40%** | 证明你能独立开发 AI 研发交付平台 |
| **自研 Agent Harness** | **20%** | 证明你理解 Coding Agent 底层原理 |
| Growing | 15% | 证明复杂工作流与多 Agent 架构能力 |
| CoinW | 15% | 证明真实 AI 业务、交易所及 Java 工程经验 |
| 百万 DAU 系统重构与无损发布 | 10% | 证明生产系统治理及技术负责人能力 |

这几个项目应该围绕一个统一的主题介绍：

> **如何将具有不确定性的大模型执行能力，纳入一个可控制、可验证、可恢复、可审计的软件研发交付系统。**

这句话可以作为你整场面试的技术主线。

---

<a id="s4"></a>

### 四、面试自我介绍，建议直接这样说

控制在 2～3 分钟。

> 面试官您好，我叫郝晨成，有 9 年 Java 后端和微服务研发经验，之前主要负责核心业务系统建设、复杂系统重构、高可用治理以及研发工程化，最近主要投入 AI Agent 和研发自动化方向。
>
> 在 CoinW 工作期间，我负责渠道代理系统的后端研发，包括多级代理关系、客户交易数据、佣金结算和对账等业务。同时也开发过面向代理商的自然语言问答 Agent，将用户提问转换为具体业务接口调用，实现拉新数据、客户交易量和佣金结算等信息的自然语言查询。
>
> 在 AI 工程实践方面，我主要有两个个人项目。一个是 Synapse Network Growing，围绕复杂业务目标的自动执行，设计了声明式工作流、状态机、Agent 协作、执行证据和人工审批机制。
>
> 另一个是最近重点开发的 AI 研发自动化交付平台，我认为这个项目和贵司目前招聘的方向非常接近。
>
> 这个平台包含 React 和 TypeScript 开发的任务看板、FastAPI 后端、Worker 调度系统，以及 Agent 执行框架。用户提交一个开发需求后，系统可以在隔离工作区中调用 Coding Agent 修改代码、补充测试、执行独立验收，最终创建 GitHub Draft PR，并核对远端提交是否与验收通过的代码版本一致。
>
> 同时，为了深入理解 Agent Runtime 的运行机制，我还使用 Python 自研了一个轻量级 Agent Harness，实现 Agent Loop、模型适配、工具调用、上下文管理、Token 预算和会话持久化。
>
> 我比较关注的一个问题是，如何保证 Agent 真正完成任务。因此在项目设计中，我重点考虑了任务幂等、并发领取、失败恢复、权限隔离、独立验收以及执行结果可追溯等问题。目前也在进一步建设基于真实仓库任务的 Agent 评测与回归机制。
>
> 我认为自己的优势在于，能够将过去在 Java 分布式系统和生产环境中积累的工程经验，与现在的 Agent 执行框架和研发自动化结合起来。

这个版本有一个好处，面试官自然就会追问你的自动研发交付平台。

而这正是你最应该引导面试官深入讨论的项目。

---

<a id="s5"></a>

### 五、第一主讲项目：Agent Workflow 研发自动化交付平台

建议面试时将你的 `agent-demo` 对外介绍为：

#### AgentFlow —— AI 驱动的研发自动化交付平台

项目代码：[Agent Demo](../README.md)

不要因为 Git 仓库名称是 `agent-demo`，就把它描述成简单的学习 Demo。可以准确地定位为个人独立开发的研发自动化平台原型。

#### 5.1 从业务问题开始介绍

建议先讲为什么做这个项目。

> 过去我在使用 Codex 等 AI Coding 工具参与实际研发时，发现代码生成只解决了研发过程中的一部分问题。
>
> 一个完整的研发需求还涉及代码仓库准备、上下文获取、代码修改、测试、结果验证、失败修复以及 Pull Request 提交。
>
> 如果这些操作主要依靠人工在聊天窗口中推动，开发者仍然需要持续关注模型的执行过程。
>
> 因此我希望建设一个研发自动化平台，让用户能够提交结构化的研发任务，由系统负责调度 Agent 完成开发，最后交付可审核的代码变更和独立验证记录。

这段介绍直接对应 Bitget 的岗位目标。

#### 5.2 展示整体项目架构

```mermaid
flowchart TB
    subgraph PLATFORM["平台交互层"]
        UI["Agent Workflow Web<br/>React + TypeScript"]
        API["FastAPI<br/>任务 API"]
        UI --> API
    end

    subgraph CONTROL["工作流控制层"]
        DB[("SQLite<br/>任务、步骤、租约和证据")]
        W["Worker"]
        SM["Workflow State Machine"]

        API --> DB
        DB --> W
        W --> SM
    end

    subgraph RUNTIME["Agent 执行层"]
        EX["AgentExecutor"]
        DS["DeepSeek Harness SDK"]
        SELF["自研 Agent Harness"]
        COD["其他 Runtime 扩展"]

        EX --> DS
        EX --> SELF
        EX -.-> COD
    end

    subgraph DELIVERY["研发交付层"]
        GIT["隔离 Git Workspace"]
        DEV["开发步骤"]
        TEST["测试生成步骤"]
        VERIFY["独立验收"]
        PR["GitHub Draft PR"]
        CHECK["远端 SHA 核对"]
    end

    SM --> EX
    DS --> GIT
    GIT --> DEV --> TEST --> VERIFY
    VERIFY -->|失败，可修复| SM
    VERIFY -->|成功| PR --> CHECK
    CHECK --> DB

    style SM fill:#dbeafe,stroke:#2563eb
    style EX fill:#ede9fe,stroke:#7c3aed
    style VERIFY fill:#dcfce7,stroke:#16a34a
    style CHECK fill:#fef3c7,stroke:#d97706
```

#### 5.3 重点讲三个模块的职责边界

你目前已经完成了非常重要的一步架构拆分。

```text
agent-demo/
│
├── agent-workflow-web/
│   └── React + TypeScript
│
├── agent-workflow/
│   ├── FastAPI
│   ├── Worker
│   ├── State Machine
│   ├── Workspace
│   ├── Verification
│   └── GitHub Delivery
│
└── agent-harness/
    ├── Agent Loop
    ├── Model Adapter
    ├── Tool Registry
    ├── Context Manager
    └── Session Manager
```

| 模块 | 负责什么 |
|---|---|
| Agent Workflow Web | 用户输入、任务状态、执行详情、错误展示和重试 |
| Agent Workflow | 决定什么时候执行、如何验证、失败如何处理 |
| Agent Harness | 决定如何调用模型和工具完成具体任务 |

这三个模块的解耦是面试重点。

你可以这样讲：

> 工作流层保存业务状态、任务执行权和交付证据。Agent Runtime 专注模型决策及工具执行。
>
> 通过统一的 AgentExecutor 接口，平台能够适配不同的 Agent Runtime，具体模型 SDK 的变化不会直接影响任务状态机和 PR 交付逻辑。

##### 必须讲清楚的一个事实

根据当前项目实际代码和 README：

- 默认自动研发交付路径使用官方 DeepSeek Harness。
- 自研 Agent Harness 能够独立运行。
- 自研引擎当前尚未拥有完整的文件编辑工具集。
- 其他 SDK 的适配需要明确区分已经完成的实现和扩展设计。

不要将官方 Harness 的代码编辑能力全部描述成自己的实现。

面试官如果现场打开源码，很容易深入追问这些细节。

---

<a id="s6"></a>

### 六、这个项目最应该深入讲的七个核心技术问题

这部分是整场技术面试的重点。

---

#### 6.1 如何保证 Agent 真的完成了开发任务？

这是我认为 Bitget 非常可能重点考察的问题，因为 JD 多次强调了独立验证。

##### 面试回答

> 大模型最终返回的文字只表示模型产生了一个结束决策。它不能直接证明代码已经正确修改，更不能证明任务满足验收条件。
>
> 所以我的工作流将 Agent 执行结果和任务验收结果分开管理。首先提取实际代码变更，生成候选提交，然后在独立环境中检出该提交并执行测试，保存测试结果和执行证据，最后核对交付 PR 的提交版本。

```mermaid
flowchart TD
    A["Agent 返回已完成"] --> B{"是否产生实际代码变更？"}

    B -->|否| X["EXECUTION_BLOCKED"]

    B -->|是| C["生成 Candidate Commit"]

    C --> D["独立检出候选提交"]

    D --> E["运行测试"]

    E --> F{"验收是否通过？"}

    F -->|否| G["保存失败证据"]
    G --> H["修复或人工介入"]

    F -->|是| I["创建 Draft PR"]

    I --> J{"PR Head SHA<br/>是否等于验收 SHA？"}

    J -->|否| K["阻止进入 READY"]
    J -->|是| L["READY"]

    style X fill:#fee2e2,stroke:#dc2626
    style E fill:#dcfce7,stroke:#16a34a
    style L fill:#dcfce7,stroke:#16a34a
```

你可以主动强调三个状态：

```text
Agent 执行完成
        ≠
业务需求验收通过
        ≠
代码已经正确交付
```

这三个状态应该分别验证。

##### 进一步加分的回答

你还可以主动指出当前实现的局限：

> 独立运行测试解决了执行环境和证据可信度问题，但如果所有测试都由 Agent 自己生成，仍然可能存在测试覆盖不足或者错误理解需求的问题。因此后续我会补充平台维护的隐藏验收用例和真实仓库回归集。

这个回答会体现你的技术成熟度。

---

#### 6.2 多个 Worker 同时领取一个任务怎么办？

这是你的 Java 后端优势所在。

你可以画出：

```mermaid
sequenceDiagram
    participant A as Worker A
    participant B as Worker B
    participant DB as Database

    A->>DB: 尝试领取 Task 100
    B->>DB: 尝试领取 Task 100

    DB-->>A: 成功，epoch=1
    DB-->>B: 领取失败

    A->>A: 调用 Agent

    Note over A: 执行时间过长，租约过期

    B->>DB: 重新领取 Task 100
    DB-->>B: 成功，epoch=2

    A->>DB: 提交结果，epoch=1
    DB-->>A: 拒绝过期执行者

    B->>DB: 提交结果，epoch=2
    DB-->>B: 提交成功
```

核心 SQL 原理示例：

```sql
UPDATE workflow_steps
SET
    status = 'RUNNING',
    worker_id = :workerId,
    lease_epoch = lease_epoch + 1,
    lease_until = :leaseUntil
WHERE step_id = :stepId
  AND (
      status = 'PENDING'
      OR (
          status = 'RUNNING'
          AND lease_until < CURRENT_TIMESTAMP
      )
  );
```

提交时再次进行校验：

```sql
UPDATE workflow_steps
SET status = 'COMPLETED'
WHERE step_id = :stepId
  AND status = 'RUNNING'
  AND worker_id = :workerId
  AND lease_epoch = :epoch
  AND lease_until > CURRENT_TIMESTAMP;
```

检查受影响的行数：

```java
if (affectedRows == 0) {
    throw new LeaseExpiredException();
}
```

这是便于面试讲解的 SQL 等价思路，具体字段以项目实现为准。

##### 最值得讲的一句话

> 我不会在大模型执行的几分钟内持续持有数据库事务。领取任务、续租和提交结果分别通过短事务完成，耗时的模型调用放在事务外，提交时重新验证执行权。

这句话可以自然引出事务隔离、并发控制、CAS 和 Fencing Token。

---

#### 6.3 如果创建 GitHub PR 成功，但网络超时怎么办？

**这是我强烈建议你在面试中主动介绍的案例。**

因为你的项目已经有真实代码和测试支持这个场景，我查看到了对应的自动化测试：

[test_response_loss_only_reads_original_operation](../agent-workflow/tests/workflow/test_automated_delivery.py#L174)

```python
def test_response_loss_only_reads_original_operation(self):

    ready = self.through_verification()

    self.lose_reply = True

    self.step(WorkflowState.UNKNOWN)

    done = self.step(WorkflowState.READY)

    self.assertEqual(
        done.operation.operation_id,
        ready.operation.operation_id
    )

    self.assertEqual(len(self.posted), 1)
```

这个案例同时体现了：

- 分布式系统一致性。
- 外部接口幂等。
- 超时恢复。
- Agent 工作流。
- GitHub 集成。
- 自动化测试。

##### 问题场景

```mermaid
sequenceDiagram
    participant W as Worker
    participant DB as Database
    participant GH as GitHub

    W->>DB: 保存 Delivery Operation
    W->>GH: 创建 Draft PR

    GH->>GH: PR 创建成功

    GH--xW: 网络中断，响应丢失

    W->>DB: 记录 UNKNOWN

    Note over W: 后续调度恢复

    W->>GH: 查询原操作对应的 PR
    GH-->>W: 返回已创建 PR

    W->>W: 核对分支和 Commit SHA
    W->>DB: 更新 READY
```

##### 面试回答

> 对于创建 PR 这类有外部副作用的操作，网络超时只能表明调用方没有获得确定结果。
>
> 如果直接重试创建请求，就可能产生重复 PR。
>
> 所以我引入了执行操作记录和 UNKNOWN 状态。当外部结果不确定时，后续调度优先查询原有操作对应的远端状态，核对分支和提交版本，再决定如何推进工作流。
>
> 同时通过故障注入测试模拟远端创建成功但响应丢失，验证最终只发生一次创建操作。

这部分还可以结合你在 CoinW 做过的佣金发放和对账业务。

```text
交易系统                       Agent 交付系统

发放佣金                       创建 GitHub PR
    ↓                              ↓
外部响应超时                   外部响应超时
    ↓                              ↓
记录处理结果未知               UNKNOWN
    ↓                              ↓
查询发放流水                   查询远端 PR
    ↓                              ↓
对账确认                       SHA 和分支核对
```

这是你区别于纯 AI 应用开发人员的优势之一。

---

#### 6.4 如何避免 Agent 修改测试，让错误代码通过？

面试官可能会问：

> 如果 Agent 写了错误代码，然后把测试改成永远通过怎么办？

你可以这样回答：

> 我将开发、测试生成和独立验收拆成不同的步骤，并对每个步骤设置允许修改的文件范围。
>
> 开发步骤负责业务代码，测试步骤负责补充测试。测试生成阶段需要限制其修改已有业务实现的能力，验收阶段在独立检出的代码版本上执行。
>
> 此外，长期方案是使用平台独立维护的隐藏测试，Agent 无法直接访问这些测试和验收规则。

你的项目已有对应的测试：

```python
test_test_agent_cannot_modify_code
```

以及：

```python
test_sandbox_denies_sibling_read_and_source_write
```

我在本次检查中实际运行了你的自动交付测试：

| 测试结果 | 数量 |
|---|---:|
| 自动交付测试总数 | 20 |
| 默认运行通过 | 19 |
| 默认跳过的隔离测试 | 1 |
| 单独开启沙箱后通过 | 1 |
| 最终失败 | 0 |

这些测试使用临时 Git 仓库及本地回放等测试环境，不能等同于 20 个真实 LLM 编程任务全部成功。

但这是非常好的现场工程证据。

---

#### 6.5 如何保证 Agent 安全？

建议从四个层面回答。

| 层次 | 安全机制 |
|---|---|
| 工作区隔离 | 每个任务使用独立代码目录 |
| 工具权限 | 限制允许执行的命令和文件范围 |
| 凭据管理 | GitHub 凭据由交付组件管理，避免直接交给模型 |
| 交付边界 | 自动创建 Draft PR，合并由维护者决定 |

```mermaid
flowchart TB
    A["Agent"] --> T["受控工具层"]

    T --> R["允许读取的文件"]
    T --> W["允许写入的目录"]
    T --> C["允许执行的测试命令"]

    A -.->|禁止直接访问| K["生产凭据"]
    A -.->|禁止直接操作| P["生产环境"]
    A -.->|禁止自动合并| M["主分支"]

    V["独立交付服务"] --> G["GitHub API"]

    style K fill:#fee2e2,stroke:#dc2626
    style P fill:#fee2e2,stroke:#dc2626
    style M fill:#fee2e2,stroke:#dc2626
```

还可以主动说明：

> 目前我的个人项目主要用于受信任仓库。对于企业级不受信任代码执行，还需要进一步使用容器或 MicroVM、网络限制、CPU 和内存限制、临时凭据以及独立的执行账户。

这个限制和你当前项目文档的实际说明是一致的。

---

#### 6.6 前端 React、TypeScript 如何实现？

这个岗位明确要求能够独立完成全栈功能交付。

你需要准备打开：

[Agent Workflow Web 项目](../agent-workflow-web/README.md)

现场介绍：

- 如何创建任务表单。
- 如何定义 TypeScript 数据结构。
- 如何与 FastAPI 对接。
- 如何刷新任务状态。
- 如何查看任务执行详情。
- 如何展示工具调用和执行消息。
- 如何处理失败重试。
- 如何避免重复提交。
- 如何防止前端状态和后端状态不一致。

重点回答：

> 前端负责展示任务状态和用户操作，实际业务状态由后端持久化。页面刷新或者浏览器关闭都不应该影响 Worker 已经领取的任务。前端的可用操作来自后端返回的状态和权限判断。

如果面试官继续问 SSE、WebSocket、轮询，可以回答：

| 方案 | 适合场景 |
|---|---|
| HTTP 轮询 | 任务状态更新、简单看板 |
| SSE | 模型流式输出、执行日志、单向进度更新 |
| WebSocket | 实时双向操作、交互式终端 |
| Kafka | 后端跨服务事件传播和异步处理 |

根据当前实际实现介绍已有方案，再讲后续演进。

---

#### 6.7 为什么选择 Python + FastAPI？岗位要求 Java 怎么办？

这个问题你需要提前准备。

推荐回答：

> 我的主要生产开发经验是 Java 和 Spring Boot。个人项目选择 Python，主要考虑 Agent SDK 生态、模型工具链以及快速验证执行框架的成本。
>
> 如果在企业内部建设研发自动化平台，我会结合现有技术栈进行设计。比如使用 Java Spring Boot 承担任务管理、身份认证、权限、事务、调度和交付控制，Python Worker 承担具体 Agent Runtime 的调用。
>
> 两者通过稳定的任务协议和执行结果协议交互。对于初期单机部署，也可以先采用模块化单体，避免过早引入分布式复杂度。

企业级演进架构可以画成：

```mermaid
flowchart TB
    WEB["React + TypeScript"] --> JAVA

    subgraph Java控制层
        JAVA["Spring Boot"]
        AUTH["认证与权限"]
        TASK["任务状态机"]
        DELIVERY["GitHub / GitLab 交付"]

        JAVA --> AUTH
        JAVA --> TASK
        JAVA --> DELIVERY
    end

    TASK --> DB[("PostgreSQL")]
    TASK --> MQ["Kafka / Task Queue"]

    MQ --> W1["Python Worker 1"]
    MQ --> W2["Python Worker 2"]

    W1 --> S1["Sandbox 1"]
    W2 --> S2["Sandbox 2"]

    S1 --> AG["Agent Runtime"]
    S2 --> AG

    AG --> MODEL["LLM"]

    W1 --> EVENT["执行事件"]
    W2 --> EVENT

    EVENT --> JAVA
    EVENT --> TRACE["Tracing / Evaluation"]

    style JAVA fill:#dbeafe,stroke:#2563eb
    style AG fill:#dcfce7,stroke:#16a34a
```

这是建议的企业级架构演进方案，需要明确与当前 Python 单机版本区分。

---

<a id="s7"></a>

### 七、第二主讲项目：自研 Agent Harness

这个项目用来回答一个很重要的问题：

> 你对 Agent 的理解，是停留在调用外部 SDK，还是理解其底层工作原理？

#### 7.1 自研 Agent Harness 架构

```mermaid
flowchart TD
    U["User Prompt"] --> S["Session Manager"]

    S --> C["Context Manager"]

    C --> B["Token Budget"]

    B --> Q{"是否需要压缩？"}

    Q -->|是| CP["Context Compressor"]
    Q -->|否| M["Model Adapter"]

    CP --> M

    M --> D{"Model Decision"}

    D -->|Call| T["Tool Registry"]

    T --> E["Tool Execution"]

    E --> R["Tool Result"]

    R --> S

    D -->|Answer| F["Final Answer"]

    S --> DB[("SQLite")]

    style C fill:#dbeafe,stroke:#2563eb
    style D fill:#fef3c7,stroke:#d97706
    style T fill:#dcfce7,stroke:#16a34a
```

#### 7.2 推荐重点讲四个技术主题

##### 主题一：Agent Loop

打开你的 [engine.py](../local-harness/src/agent_harness/engine.py)。

解释：

```python
for step in range(max_steps):

    context = context_manager.build(history)

    decision = model.decide(context)

    if isinstance(decision, Answer):
        return decision.text

    if isinstance(decision, Call):

        result = execute_tool(decision)

        history.append(result)
```

重点讲清：

- 一个 Session 可以包含多个 Turn。
- 一个 Turn 可以包含多个 Step。
- 为什么模型调用后还要继续循环。
- 为什么 Tool Result 需要关联 Call ID。
- 最大执行步数和超时如何控制。
- 最后一轮为什么需要防止产生无法继续处理的工具调用。

##### 主题二：Context Engineering

面试官很可能问：

> 一个真实仓库存在几千个文件，你怎么交给大模型？

建议分成两个层次回答。

**你当前实现的上下文管理能力：**

- Session 完整历史与有效上下文分离。
- Token 预算管理。
- 历史摘要压缩。
- 最近消息保留。
- 工具调用与结果关联。
- 模型实际使用量校准。

**针对真实仓库进一步设计的检索策略：**

```mermaid
flowchart TD
    A["用户开发需求"] --> B["提取业务关键词和代码符号"]

    B --> C["目录及仓库结构"]
    B --> D["ripgrep 关键词检索"]
    B --> E["AST / LSP 符号检索"]
    B --> F["语义检索"]

    C --> G["候选文件集合"]
    D --> G
    E --> G
    F --> G

    G --> H["相关性排序与去重"]
    H --> I["Token Budget"]
    I --> J["按需读取代码片段"]
    J --> K["LLM 决策"]
```

你可以说：

> 对于代码仓库，类名、方法名、错误信息和调用关系通常具有很高的信息价值。我会优先使用精确搜索、符号检索和依赖关系定位代码，再结合语义检索补充自然语言与业务实现之间的匹配。最后由 Token Budget 控制进入模型的上下文。

不要一听到上下文检索就只回答向量数据库和 RAG。

---

##### 主题三：上下文压缩后如何保证不丢信息？

推荐回答：

> 我会保留完整原始 Session 作为历史记录，在构建模型请求时根据 Token 预算生成有效上下文。
>
> 对于过长历史，可以采用增量摘要，并优先保留用户的原始目标、必须满足的验收条件、关键技术决策、文件路径、失败测试及尚未完成的工作。
>
> 工具调用和结果需要作为关联单元处理，避免压缩后只保留调用却丢失结果，导致模型接口协议错误或者重复执行。

然后继续讲如何评测压缩策略是否有效。

```text
策略 A：保留最近 N 条消息
策略 B：全量历史摘要
策略 C：增量摘要 + 关键约束保留

同一批仓库任务运行对比：

任务通过率
Token 消耗
上下文遗漏率
重复读取文件次数
```

##### 主题四：工具调用结果如何验证？

```text
模型生成 Tool Call
        ↓
检查工具是否注册
        ↓
检查参数是否合法
        ↓
检查执行权限
        ↓
执行工具
        ↓
检查退出码和实际产出
        ↓
写入 Tool Result
        ↓
继续模型决策
```

例如模型调用 Maven 测试：

```bash
mvn test
```

不能只根据模型生成的自然语言或者命令输出中包含 `SUCCESS` 判断。

还应该检查：

- 进程退出码。
- 实际执行测试数量。
- 是否出现失败或错误。
- 是否跳过测试。
- 测试报告是否真实生成。
- 测试对应的代码版本是否正确。

---

<a id="s8"></a>

### 八、第三个项目：Growing 应该讲什么？

建议介绍 5～8 分钟。

项目：[Synapse-Network-Growing](/Users/cliff/workspace/agent/Synapse-Network-Growing/README.md)

Growing 系统中有很多业务概念，但针对 Bitget 这次面试，建议集中介绍以下五个机制。

| Growing 机制 | 面试重点 |
|---|---|
| Declarative Workflow | 工作流的声明式定义和扩展能力 |
| State Machine Runner | 确定性状态流转 |
| Blackboard | Agent 之间共享信息和中间产物 |
| Evidence | 基于外部证据判断执行结果 |
| Human Gate | 高风险操作和异常场景人工介入 |

#### 推荐介绍话术

> Growing 是我个人开发的一个 Agent-first 自动化运营平台。系统将目标、业务信号和事件转化为可执行的工作流。
>
> 这个项目主要解决多个 Agent 如何协同完成复杂任务的问题。
>
> 我通过声明式工作流描述任务依赖和执行条件，通过状态机控制实际流程，通过 Blackboard 共享中间状态，通过 Evidence 保存执行结果，并在高风险或者无法继续判断的环节引入人工审批。
>
> 这些机制也可以复用到研发自动化场景。例如开发 Agent、测试 Agent、Reviewer Agent 可以各自负责一个阶段，由工作流控制状态和执行边界。

#### Growing 和 Agent Workflow 的区别怎么回答？

面试官可能会问：

> 你已经有一个 Growing 工作流，为什么又写了一个 Agent Workflow？

推荐这样回答：

| 对比 | Growing | Agent Workflow |
|---|---|---|
| 定位 | 通用业务自动化控制平台 | 研发自动化交付 |
| 关注点 | 目标、规划、业务流程 | 代码、验证、PR |
| 编排方式 | 声明式复杂工作流 | 针对研发流程的状态机 |
| 核心产物 | 业务结果和执行证据 | Git Commit、测试报告、PR |
| 技术研究 | 多 Agent 协作 | Coding Agent 与 Harness |

> Growing 更偏通用工作流和多 Agent 业务编排。Agent Workflow 则选择一个相对明确的研发场景，深入研究真实代码工作区、测试隔离、候选版本验证以及 PR 交付的一致性问题。

---

<a id="s9"></a>

### 九、CoinW 应该讲什么？

CoinW 是你的实际工作经验，而且 Bitget 同样属于交易所业务，这部分一定要讲。

不过我建议将 CoinW 分成两个技术案例。

#### 9.1 案例一：自然语言问答 Agent

你的简历中明确写了：

- 拉新数据。
- 直属客户交易量。
- 佣金结算数据。

这些已经足够构建一个有实际业务价值的 Tool Calling 示例。

假设代理商提问：

> 帮我查询上个月直属客户的合约交易量和佣金收入。

大模型可能生成如下工具调用，以下为原理示例：

```json
{
  "name": "query_agent_statistics",
  "arguments": {
    "period": "LAST_MONTH",
    "customer_scope": "DIRECT",
    "business_type": "FUTURES"
  }
}
```

服务端再根据登录身份和权限确定代理商范围。

```mermaid
flowchart TD
    U["代理商自然语言提问"] --> L["LLM 意图识别"]

    L --> TC["结构化 Tool Call"]

    TC --> V["参数校验"]

    V --> AUTH["服务端身份和数据权限校验"]

    AUTH --> API["渠道业务 API"]

    API --> DB[("交易量 / 拉新 / 佣金数据")]

    DB --> R["结构化查询结果"]

    R --> M["自然语言回答"]

    style AUTH fill:#fee2e2,stroke:#dc2626
    style TC fill:#dbeafe,stroke:#2563eb
```

面试时尤其要讲安全：

> 模型可以负责判断查询什么指标，但代理商身份、数据权限和查询范围必须由业务服务端控制。对于真实交易量、余额和佣金数据，最终回答应以业务接口返回值为事实依据。

涉及你实际系统当时没有实现的机制，需要说明是后续改进思路。

#### 9.2 案例二：渠道佣金结算和对账

这一部分可以直接证明 Java 工程能力。

建议准备一个你真实经历过的：

- 佣金重复发放。
- 数据延迟导致结算差异。
- 多级代理业绩归属。
- 发放超时和结果确认。
- 对账差异排查。
- 历史数据修复。

选择其中你实际负责过、能够说清细节的案例。

面试官问 Agent 如何保证可靠性时，你可以将交易系统的经验迁移过来。

| CoinW 工程经验 | Agent 平台对应能力 |
|---|---|
| 结算单号 | Task ID |
| 发放流水 | Delivery Operation |
| 防重复发放 | 防重复创建 PR |
| 对账 | 远端交付结果核验 |
| 补偿任务 | 自动恢复和重试 |
| 佣金明细记录 | Agent 执行证据 |
| 数据权限 | Agent 工具权限 |

这种跨领域工程经验是你的特色。

---

<a id="s10"></a>

### 十、你以前的百万 DAU 项目也必须准备

JD 有一部分很多 AI 候选人可能会忽略。

它要求能够分析复杂遗留系统、评估兼容性风险、制定迁移方案、分阶段发布，并对生产结果负责。

而你的简历刚好有很强的对应经验。

#### 10.1 百万 DAU 平台重构

你简历中提到了：

- 全球 1v1 视频交友平台。
- 百万级 DAU。
- 用户、鉴权、金币、第三方支付模块拆分。
- 重构历时 9 个月。
- 通过前后端埋点核对迁移结果。
- 比较接口 QPS、响应时间及错误日志。

这是很有分量的生产案例。

建议使用 STAR 方式组织：

| 环节 | 你应该讲什么 |
|---|---|
| Situation | 原有系统架构和业务规模 |
| Task | 为什么要拆分，自己负责哪些服务 |
| Action | 数据兼容、接口迁移、验证、发布和监控 |
| Result | 实际上线结果及可量化变化 |

重点讲清一个具体模块的迁移全过程。

例如：

```text
旧用户服务
    ↓
定义新旧接口兼容规则
    ↓
拆分独立服务
    ↓
验证登录与鉴权数据
    ↓
逐步切换流量
    ↓
监控 QPS、RT 和错误率
    ↓
确认迁移结果
```

其中具体迁移方式要按你的真实经历讲。

#### 10.2 Jenkins + Consul 无损发布

你简历中的这个经历也很契合。

```mermaid
sequenceDiagram
    participant J as Jenkins
    participant C as Consul
    participant S as Application
    participant G as Gateway

    J->>C: 摘除待部署实例
    C-->>G: 更新可用实例
    J->>S: 停止并部署新版本
    J->>S: 检查服务就绪
    S-->>J: Ready
    J->>C: 恢复实例
    C-->>G: 恢复流量
```

面试时可以进一步延伸到 Agent 平台如何灰度。

```text
新 Prompt / 新执行策略
        ↓
固定任务集回归
        ↓
内部测试仓库运行
        ↓
少量任务灰度
        ↓
对比成功率和成本
        ↓
扩大流量或回滚
```

这正好能够把传统工程能力与 Agent 工程能力结合起来。

---

<a id="s11"></a>

### 十一、你当前最需要补齐的项目：Agent Evaluation

**这是我认为你面试前投入时间回报最高的方向。**

你已经有自动交付、有测试、有工作流，但完整的 Agent 效果评测还需要独立建设。

岗位明确要求：

- 基于真实仓库的评估任务集。
- 历史回归基线。
- Prompt、上下文、技能及执行策略版本管理。
- 独立验收。
- 任务通过率。
- 人工返工时间。
- 单任务成本。
- 高频失败分析。

#### 11.1 首先分清两类测试

| 对比 | 平台自动化测试 | Agent 效果评测 |
|---|---|---|
| 测试对象 | Worker、API、状态机 | 模型和 Agent 的任务完成能力 |
| 输入 | 预定义代码、模拟请求 | 真实仓库开发任务 |
| 是否需要真实 LLM | 通常可以不需要 | 通常需要 |
| 是否有随机性 | 较低 | 较高 |
| 判断依据 | 代码断言 | 独立验收结果 |
| 结果 | 测试是否通过 | 成功率、稳定性、质量、成本 |

你目前已经具备不错的平台自动化测试基础。

下一步需要补充 Agent 效果评测。

#### 11.2 面试前建议先实现一个小规模版本

先准备 10～20 个真实仓库任务。

```text
evals/
├── datasets/
│   ├── task-001/
│   │   ├── task.yaml
│   │   └── acceptance/
│   ├── task-002/
│   └── task-003/
│
├── versions/
│   ├── baseline.yaml
│   └── candidate.yaml
│
├── runner.py
├── evaluator.py
├── comparator.py
└── reports/
```

任务可以从你自己的 Synapse Network、Growing、Agent Demo 历史提交中提取。

| 任务 | 验收方式 |
|---|---|
| 修复任务重复领取 | 并发测试 |
| 修复 PR 响应丢失重复创建 | 故障注入 |
| 修复过期 Worker 提交结果 | 租约测试 |
| 增加 API 参数校验 | HTTP 集成测试 |
| 修复 React 页面状态错误 | Playwright |
| 修复上下文压缩遗漏 | 上下文断言 |
| 修复凭据日志泄露 | 日志脱敏断言 |

#### 11.3 最有价值的评测实验

例如比较两种 Agent 策略：

```text
Version A

直接读取完整文件
通用 Prompt
默认上下文策略

Version B

先搜索再按需读取
保留关键验收约束
限制重复工具调用
```

固定其他条件，记录：

| 指标 | Baseline | Candidate |
|---|---:|---:|
| 任务数量 | 实测 | 实测 |
| 任务通过率 | 实测 | 实测 |
| 平均 Token | 实测 | 实测 |
| 单任务成本 | 实测 | 实测 |
| 平均修复轮次 | 实测 | 实测 |
| 平均返工时间 | 人工记录 | 人工记录 |
| 新增回归任务 | — | 实测 |

如果想准确归因，最好每次只改变一种策略，再重复运行同一批任务。

**哪怕只有 10 个真实任务、每个版本重复运行 3 次，也比一份只有架构图而没有真实结果的评测方案更有说服力。** 但要主动说明样本量有限，不能直接推断大规模生产效果。

---

<a id="s12"></a>

### 十二、现场面试应该如何演示？

建议提前准备一个 5～8 分钟的 Demo。

我推荐选择你真实工程中已经实现的案例：

#### 案例：修复创建 PR 时网络响应丢失导致的重复交付问题

这个案例比简单写一个 CRUD 接口更能体现高级工程能力。

##### 第一步：展示问题

```text
工单 #1024

问题描述：

GitHub 已经成功创建 Draft PR，
但是 Worker 没有收到成功响应。

当前实现可能重复创建 PR。

要求：

1. 禁止重复创建 PR。
2. 保留原始交付操作编号。
3. 支持从 UNKNOWN 状态恢复。
4. 最终远端 SHA 必须与验收 SHA 一致。
5. 增加故障注入测试。
```

##### 第二步：展示任务看板

展示：

- 需求和验收条件。
- 仓库地址、目标分支。
- 执行状态。
- 当前步骤。
- Agent 消息记录。

##### 第三步：展示 Agent 修改的实际代码

打开 Git Diff。

重点说明：

- 为什么增加 UNKNOWN 状态。
- 为什么不能直接重新创建 PR。
- 如何回读远端状态。
- 如何保证原操作只创建一次。

##### 第四步：展示独立测试

你已经有测试可以直接作为工程证据。

```bash
cd /Users/cliff/workspace/agent-demo/agent-workflow

../.venv/bin/python -m unittest \
  tests.workflow.test_automated_delivery.DeliveryTests.test_response_loss_only_reads_original_operation \
  -v
```

再展示：

```bash
../.venv/bin/python -m unittest \
  tests.workflow.test_automated_delivery.DeliveryTests.test_wrong_pr_head_blocks \
  -v
```

##### 第五步：展示最终交付证据

```text
Candidate Commit SHA
         ↓
Independent Verification Report
         ↓
Remote PR Head SHA
         ↓
一致性核对
         ↓
READY
```

如果有真实由 Agent 生成的 PR，优先展示那条 PR。已有测试只能证明相关系统行为，不能单独证明对应代码是由 Agent 自动实现的。

---

<a id="s13"></a>

### 十三、我预测面试官最可能追问的 20 个技术问题

#### Agent 执行引擎

| 编号 | 问题 |
|---|---|
| 1 | [Agent 和普通 LLM API 调用有什么区别？](#q1) |
| 2 | [Agent Loop 如何实现，什么时候退出？](#q2) |
| 3 | [如何防止 Agent 无限循环和重复工具调用？](#q3) |
| 4 | [如何从一个大型代码仓库中选择有效上下文？](#q4) |
| 5 | [上下文压缩后如何保证关键需求不丢失？](#q5) |
| 6 | [Tool Calling 如何进行参数验证和权限控制？](#q6) |
| 7 | [为什么需要 Skills？Skills 和 Tools 有什么区别？](#q7) |

#### 工作流与系统可靠性

| 编号 | 问题 |
|---|---|
| 8 | [为什么使用状态机，而不让模型自己决定整个流程？](#q8) |
| 9 | [两个 Worker 如何避免重复领取同一个任务？](#q9) |
| 10 | [Worker 执行过程中宕机如何恢复？](#q10) |
| 11 | [租约过期后旧 Worker 继续执行怎么办？](#q11) |
| 12 | [GitHub PR 创建成功后响应丢失怎么办？](#q12) |
| 13 | [如何保证自动开发的代码没有越权修改？](#q13) |
| 14 | [如何处理模糊需求和无法验证的任务？](#q14) |

#### 评测与工程化

| 编号 | 问题 |
|---|---|
| 15 | [如何判断一次 Agent 任务真正完成？](#q15) |
| 16 | [如何建设真实仓库评测集？](#q16) |
| 17 | [如何判断 Prompt 修改是否产生回归？](#q17) |
| 18 | [如何计算 Token 成本与人工返工成本？](#q18) |
| 19 | [如何设计 Agent 执行链路追踪和失败归因？](#q19) |
| 20 | [如果平台要同时执行 1000 个开发任务，架构如何扩展？](#q20) |

这 20 个问题，建议你都准备一个自己的项目案例和具体代码入口。

---

<a id="s14"></a>

### 十四、你现在的简历有一个明显的问题

我查看了你这份 [郝晨成-AI方向优化版.docx](/Users/cliff/Desktop/简历/郝晨成-AI方向优化版.docx)。

当前简历中有：

- Synapse-Network。
- Synapse-Network-Growing。
- CoinW。
- Codex AI 辅助研发。
- MCP、RAG、Agent Workflow。

但是没有将你最新的 Agent Harness 与 Agent Workflow 作为独立重点项目充分体现出来。

而且 Growing 的描述中有一句：

> 与 Dify 关注的 Agentic Workflow、工具编排、可观测性、人机协同审批有较强对应关系。

这明显更适合之前针对 Dify 的岗位表达。

针对 Bitget，我建议替换成真实的工程设计和交付能力。

#### 建议新增的简历项目描述

##### AgentFlow｜AI 研发自动化交付平台与 Agent Runtime（个人项目）

**技术栈：Python、FastAPI、React、TypeScript、SQLite、Git、GitHub API、DeepSeek Harness SDK**

- 独立设计并开发面向真实 Git 仓库的 AI 研发交付平台，覆盖需求提交、任务调度、代码修改、测试生成、独立验收及 Draft PR 交付。
- 设计基于状态机、执行租约和领取代次的 Worker 调度机制，处理并发领取、执行超时、过期结果提交及异常恢复。
- 通过隔离 Git 工作区、候选提交、测试报告及远端 PR Head SHA 核对机制，建立从代码修改到交付确认的验证链路。
- 针对外部交付响应丢失、重复提交及远端版本不一致等场景设计恢复机制，并通过临时 Git 仓库、故障注入和自动化测试验证。
- 开发 React + TypeScript 任务看板，支持任务提交、执行状态、消息记录、失败重试及 PR 结果查询。
- 自研轻量级 Agent Harness，实践模型适配、Agent Loop、工具调用、上下文预算、增量摘要及会话持久化，并通过执行器接口解耦工作流和 Agent Runtime。

这部分能够直接对应岗位中的大部分开发职责。

完整效果评测的内容等实际落地后再补充。

---

<a id="s15"></a>

### 十五、如果距离面试还有 5 天，我建议这样安排

| 时间 | 准备内容 | 最终产出 |
|---|---|---|
| 第一天 | 整理项目架构和现场演示 | 一个成功任务和一个失败恢复案例 |
| 第二天 | 深入 Agent Harness 和上下文管理 | 能白板手写 Agent Loop |
| 第三天 | 建设小型评测集和版本对比 | 一份真实评测报告 |
| 第四天 | Java 并发、事务、幂等、Worker 调度 | 5 个可靠性问题的完整回答 |
| 第五天 | React、TypeScript、沙箱、项目复盘 | 一次完整模拟面试 |

如果时间只有一天，我建议优先准备：

1. 研发自动化平台完整 Demo。
2. PR 响应丢失与重复交付问题。
3. Worker 租约、幂等与异常恢复。
4. Agent Loop、上下文管理与工具执行。
5. 独立验收和 Agent 评测体系。
6. CoinW 与百万 DAU 系统重构案例。

---

<a id="s16"></a>

### 十六、最后，我对你这次面试的判断

你最大的优势有三个：

**第一，9 年 Java 生产工程经验。** 你可以将交易系统、微服务一致性、佣金对账和发布治理等经验自然迁移到 Agent 平台。

**第二，有能够打开源码、运行测试、展示交付产物的个人 Agent 工程。** 这非常符合该岗位强调的实际开发能力。

**第三，你已经同时接触了 Agent Runtime 和 Workflow Control Plane。** 能够区分模型决策、工具调用、状态机控制和外部验收的职责。

目前最需要证明的三个方面：

- React、TypeScript 和前后端独立开发深度。
- 真实仓库 Agent 评测及量化优化成果。
- 面对 AI 生成的代码，你能否独立解释、审核、调试和修改。

**如果我是你，这次面试会把 Agent Workflow 放在第一位，现场打开项目，展示一个任务从需求到 Draft PR 的完整过程，然后通过源码深入讲解为什么要有状态机、执行租约、独立验收、UNKNOWN 状态以及 SHA 一致性校验。**

最后再使用自研 Harness、Growing、CoinW 和过去的 Java 架构经验，证明自己具备建设整个研发自动化平台的能力。

这比单独介绍自然语言问答 Agent，或者泛泛介绍一个多 Agent 平台，更贴合 Bitget 这次招聘的实际需求。

<a id="part2"></a>

## 第二部分｜20 个问题的口述答案和源码走读

1. [Agent 和普通 LLM API 调用有什么区别？](#q1)
2. [Agent Loop 如何实现，什么时候退出？](#q2)
3. [如何防止 Agent 无限循环和重复工具调用？](#q3)
4. [如何从一个大型代码仓库中选择有效上下文？](#q4)
5. [上下文压缩后如何保证关键需求不丢失？](#q5)
6. [Tool Calling 如何进行参数验证和权限控制？](#q6)
7. [为什么需要 Skills？Skills 和 Tools 有什么区别？](#q7)
8. [为什么使用状态机，而不让模型自己决定整个流程？](#q8)
9. [两个 Worker 如何避免重复领取同一个任务？](#q9)
10. [Worker 执行过程中宕机如何恢复？](#q10)
11. [租约过期后旧 Worker 继续执行怎么办？](#q11)
12. [GitHub PR 创建成功后响应丢失怎么办？](#q12)
13. [如何保证自动开发的代码没有越权修改？](#q13)
14. [如何处理模糊需求和无法验证的任务？](#q14)
15. [如何判断一次 Agent 任务真正完成？](#q15)
16. [如何建设真实仓库评测集？](#q16)
17. [如何判断 Prompt 修改是否产生回归？](#q17)
18. [如何计算 Token 成本与人工返工成本？](#q18)
19. [如何设计 Agent 执行链路追踪和失败归因？](#q19)
20. [如果平台要同时执行 1000 个开发任务，架构如何扩展？](#q20)

<a id="q1"></a>

### 1. Agent 和普通 LLM API 调用有什么区别？

**现场回答**　一次模型调用会产生一条响应。Agent 还要把响应解释成行动，执行后获取新的环境事实，再决定下一步。比如 CoinW 查询直属客户交易量，模型提出查询，后端依据登录身份确定可查范围，接口结果才是回答中的数字来源。研发任务则要在修改之后看测试和 Git 差异。

**核心源码**　[run · engine.py L52–59](../local-harness/src/agent_harness/engine.py#L52-L59)

```python
model_calls += 1
decision = model.decide(request_history)
check_timeout()

if not isinstance(decision, (Call, Answer)):
    raise TypeError(f"未知的模型决策类型：{type(decision)}")

if isinstance(decision, Answer):
```

**代码怎么讲**　模型适配层将输出归一为 Call 或 Answer，其他类型立即拒绝。Call 有名称、参数和关联 ID，运行时负责真正执行并写回结果。Answer 结束这轮推理，工作流另行判断是否能交付。

**追问与边界**　即使只调用一次工具，也可以完成简单查询。是否需要循环取决于下一步是否依赖工具结果。CoinW 例子按简历业务说明原理，展示的源码来自个人项目。

延伸阅读 · [contracts.py](../local-harness/src/agent_harness/contracts.py)

<a id="q2"></a>

### 2. Agent Loop 如何实现，什么时候退出？

**现场回答**　一次 Session 可跨多次提问。每次 run 创建一个 turn_id，用户输入只追加一次，每次决策前重新构造请求。模型选择工具时先保存调用，再执行工具并把结果写回同一轮，下一步才能看到刚查到的事实。

**核心源码**　[run 的决策循环 · engine.py L42–54](../local-harness/src/agent_harness/engine.py#L42-L54)

```python
for step in range(max_steps):
    check_timeout()

    # 上下文管理器只选择本轮输入，工具请求和结果仍追加到原始会话。
    if context_manager is not None:
        request_history = context_manager.build(history)
        check_timeout()
    else:
        request_history = history.snapshot()

    model_calls += 1
    decision = model.decide(request_history)
    check_timeout()
```

**代码怎么讲**　沿 engine.py 第 37、53、130、152、165 行打断点。用查询磁盘空间演示，两次决策可以分别是 Call 和 Answer。模型调用数与工具调用数应分开统计，工作流的开发步骤还可能包含完整的多次决策。

**追问与边界**　第 69 行返回 EngineResult。原文里的 return decision.text 是教学简写。默认自动开发走官方 SDK，不能把这个自研循环当成官方 SDK 的内部代码。

延伸阅读 · [test_engine.py](../local-harness/tests/engine/test_engine.py)

<a id="q3"></a>

### 3. 如何防止 Agent 无限循环和重复工具调用？

**现场回答**　我用三道限制控制失控执行。第一道拒绝同一 call_id 重放，第二道限制最大决策次数，第三道用单调时钟检查期限。最后一次如果仍请求工具，就停止，避免发生模型已没有机会读取结果的副作用。

**核心源码**　[调用去重与步数上限 · engine.py L74–85](../local-harness/src/agent_harness/engine.py#L74-L85)

```python
if not decision.call_id.strip():
    raise ValueError("工具调用 ID 不能为空")

# 检查是否重复调用
if decision.call_id in executed_call_ids:
    raise RuntimeError(
        f"重复的工具调用 ID：{decision.call_id}"
    )
# 最后一轮不再执行工具
# 因为已经没有下一轮可以读取工具结果
if step == max_steps - 1:
    raise StepLimitReached(outcome(FinishReason.MAX_STEPS))
```

**代码怎么讲**　executed_call_ids 从历史工具结果中初始化。max_steps=2 时第一步可调用工具，第二步必须给出答案。超过限制会带着已执行计数退出，调用方能识别失败原因。

**追问与边界**　新 ID 重复相同参数仍能绕过 ID 去重。可扩展为工具名、规范化参数和工作区版本的组合检测，连续结果无变化才停止。同步调用前后检查时间无法打断卡死的子进程，还需底层超时和进程回收。

<a id="q4"></a>

### 4. 如何从一个大型代码仓库中选择有效上下文？

**现场回答**　我先固定仓库和基线，把任务标题、验收条件、候选版本交给执行器。修复轮优先带入与本次提交匹配的失败断言。面对大仓库，我会从错误栈、精确符号和相关测试开始，再沿调用关系读取必要文件。

**核心源码**　[_build_prompt · runner.py L335–346](../agent-workflow/src/agent_workflow/workflow/scheduling/runner.py#L335-L346)

```python
if (
        report is not None
        and run.candidate_sha
        and report.run_id == run.run_id
        and report.candidate_sha == run.candidate_sha
        and report.verdict is Verdict.FAIL
):
    # 一份报告可能同时包含通过和失败的检查项。没有失败项时省略整个小节。
    failures = [check.label for check in report.checks if not check.passed]
    if failures:
        lines.append("上次验收未通过的检查项（仅作参考）：")
        lines.extend(f"- {label}" for label in failures)
```

**代码怎么讲**　这里同时核验 run_id、candidate_sha 和 FAIL。候选从 A 变成 B 后，A 的旧失败报告不应成为 B 当前失败的证据。只加入失败标签，完整会话由运行时另行管理。

**追问与边界**　当前代码能证明任务上下文选择。全仓 AST、LSP 和向量召回是扩展方案。可以用一个同名类分布在两个模块的案例测试定位精度，记录改对模块的比例及首次有效编辑前读取的 Token。

延伸阅读 · [manager.py](../local-harness/src/agent_harness/context/manager.py)

<a id="q5"></a>

### 5. 上下文压缩后如何保证关键需求不丢失？

**现场回答**　我保留原始消息，按整轮划分历史和当前输入。摘要记录覆盖到哪里，以及对应历史前缀的指纹。下次请求复用前先核验前缀，只摘要新增移出的历史，近期原文和当前轮继续保留。

**核心源码**　[SummaryStrategy.build · strategy.py L149–155](../local-harness/src/agent_harness/context/summary/strategy.py#L149-L155)

```python
if self.meter.count(input_messages) + self.tool_tokens > self.threshold_tokens:
    raise ValueError("超过阈值", self.threshold_tokens)
# 对应第 5 步，最终计量通过且覆盖位置前进后，只提交新摘要的纯正文。
# 保留原始前缀和读取到的旧检查点，让存储层核对版本，冲突时不要覆盖其他写入。
if new_stop > stop and new_summary_text is not None:
    self.store.save(session.session_id, checkpoint, history[:new_stop], new_summary_text)
return input_messages
```

**代码怎么讲**　最终预算包含工具定义。超过阈值时抛错，不提前保存检查点。只有覆盖位置推进且有新摘要时才保存。第 83–91 行附近的范围和指纹检查能发现摘要与历史错配。

**追问与边界**　指纹能证明摘要对应哪段历史，无法证明语义完整。我会在首轮放入“禁止改公共接口”，中间插入长日志，最后检查实际 diff 和兼容性测试，并比较滑窗与摘要策略。

延伸阅读 · [compressor.py](../local-harness/src/agent_harness/context/summary/compressor.py)

<a id="q6"></a>

### 6. Tool Calling 如何进行参数验证和权限控制？

**现场回答**　我把工具描述、运行时参数校验和权限判断分开。模型先从工具清单选名称，执行端按名称查注册表，解析参数，再由服务端决定允许的资源范围。CoinW 的代理身份和渠道范围应从登录态推导，不能信任模型给出的任意代理 ID。

**核心源码**　[工具参数解析 · engine.py L104–121](../local-harness/src/agent_harness/engine.py#L104-L121)

```python
# 大模型返回的是 JSON 字符串
# 需要转换成 Python 字典
try:
    arguments = json.loads(
        decision.arguments_json
    )

except json.JSONDecodeError as exc:
    raise ValueError(
        "工具参数不是合法的 JSON"
    ) from exc

# 确认参数是字典
# 因为后面需要使用 **arguments 解包
if not isinstance(arguments, dict):
    raise ValueError(
        "工具参数必须是 JSON 对象"
    )
```

**代码怎么讲**　第 93 行查 tools，下面的代码只保证 JSON 合法且顶层为对象。第 152 行解包调用，第 156 行检查结果类型。结果是字符串也不能证明业务成功，具体工具还要验证状态码和数据结构。

**追问与边界**　当前引擎没有在这里执行完整 JSON Schema 校验。可在调用前增加字段类型、枚举、额外参数检查，并对敏感写入增加审批及幂等键。现场可演示未知工具、数组参数和错误返回类型。

延伸阅读 · [registry.py](../local-harness/src/agent_harness/tools/registry.py)

<a id="q7"></a>

### 7. 为什么需要 Skills？Skills 和 Tools 有什么区别？

**现场回答**　Tool 是可以调用的具体能力，比如查询磁盘空间。Skill 是针对一类任务整理的步骤、适用条件、约束和验收方法。以 Java 修复为例，Skill 说明怎样定位模块和验证兼容性，搜索、读文件、运行测试由受控工具完成。

**核心源码**　[create_default_registry · bootstrap.py L11–22](../local-harness/src/agent_harness/tools/bootstrap.py#L11-L22)

```python
registry.register(

    # 工具唯一名称，模型通过这个名称请求调用工具
    name="get_disk_space",

    # 绑定本地 Python 函数，注意不要加括号
    tool=system_info.get_disk_space,

    # 提供给大模型的工具描述
    description="查询当前电脑的磁盘总容量、已使用容量和剩余可用空间。",

    # 工具参数的 JSON Schema
```

**代码怎么讲**　这段把工具名称、Python 函数、描述和参数定义绑定起来。展示时指出函数引用与实际调用的区别。Growing 声明式流程决定哪些节点可运行，Skill 则帮助节点完成具体任务。

**追问与边界**　自研默认注册展示的是磁盘工具。若扩展 Skill，我会按任务按需加载，记录版本摘要和引用工具，再用固定样本验证。Skill 内容不能扩大工具权限，完整 Skill 路由属于后续实现。

<a id="q8"></a>

### 8. 为什么使用状态机，而不让模型自己决定整个流程？

**现场回答**　模型适合判断应该修改哪段代码。允许重新开发几次、什么证据可以发布、什么状态必须停止，由状态机统一约束。Growing 的工作流处理不同运营场景，Agent Workflow 将同样的分工收敛到开发、验证和交付。

**核心源码**　[transition · state.py L148–157](../agent-workflow/src/agent_workflow/workflow/domain/state.py#L148-L157)

```python
if state is WorkflowState.VERIFYING and event is WorkflowEvent.TEST_FAILED:
    return WorkflowState.EXECUTING if retries_left > 0 else WorkflowState.BLOCKED

# 3. 处理固定迁移。内层括号把 state 和 event 组成一个键，get 一次取出目标状态。
# 例如 (PENDING, CLAIMED) 命中 EXECUTING，而 (READY, CLAIMED) 查不到，返回 None。
next_state = _TRANSITIONS.get((state, event))
if next_state is None:
    # 非法组合要拒绝并让调用方保留原状态。BLOCKED 专用于规则明确要求暂停的情况。
    raise ValueError(f"状态 {state} 不允许接收事件 {event}")
return next_state
```

**代码怎么讲**　只有 VERIFYING 收到 TEST_FAILED 才根据剩余修复预算回到 EXECUTING 或进入 BLOCKED。其他合法组合查固定迁移表，非法事件抛错。迁移函数算下一状态，持久层负责提交及扣预算。

**追问与边界**　给面试官一个反例，READY 再收到 CLAIMED 不应重新开发。还要区分业务修复与验收环境故障，后者如果直接反馈给模型，很可能导致它在正确代码上做无关修改。

延伸阅读 · [test_workflow_state.py](../agent-workflow/tests/workflow/test_workflow_state.py)

<a id="q9"></a>

### 9. 两个 Worker 如何避免重复领取同一个任务？

**现场回答**　两个 Worker 可以同时查到同一个候选，但查询只提供线索。领取时使用 BEGIN IMMEDIATE，在同一个写事务里再读并检查资格，然后条件更新步骤、工单版本和事件。只有得到有效票据的 Worker 才调用执行器。

**核心源码**　[SQLite Worker 的 claim · sqlite_worker.py L160–173](../agent-workflow/src/agent_workflow/workflow/persistence/sqlite_worker.py#L160-L173)

```python
deadline = now + ttl
timestamp, fraction = lease_parts(now)
updated_step = db.execute("""
    UPDATE workflow_steps
    SET status = 'RUNNING', owner = ?, epoch = epoch + 1,
        lease_until = ?, lease_fraction = ?, next_retry_at = NULL, updated_at = ?
    WHERE run_id = ? AND step_id = ? AND epoch = ? AND status = ?
      AND (
          (status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= ?))
          OR (status = 'RUNNING' AND (lease_until, lease_fraction) <= (?, ?))
      )
    RETURNING epoch
""", (worker, *lease_parts(deadline), timestamp, run_id, step_id,
      step.epoch, step.status, timestamp, timestamp, fraction)).fetchone()
```

**代码怎么讲**　看 WHERE 中的工单、步骤、旧 epoch 和状态。待执行必须到达重试时间，运行中必须已经过期。成功后递增 epoch，清空下次重试时间。数据库事务在发起长时间模型请求前结束。

**追问与边界**　测试可以让两个连接用同一快照竞争，断言只有一张有效票据。Java 迁移时可以用 Spring 短事务与条件更新，按受影响行数判断。SQLite 的单写者限制不能直接外推到多机吞吐。

延伸阅读 · [test_workflow_lease.py](../agent-workflow/tests/workflow/test_workflow_lease.py)

<a id="q10"></a>

### 10. Worker 执行过程中宕机如何恢复？

**现场回答**　Worker 重启后先等旧租约过期，再看执行日志。执行前崩溃、已产生候选但未落工单、外部调用可能已生效，这三类情况要分别处理。只有确认可执行或可安全重试时才再次调用。

**核心源码**　[_recover_or_execute · runner.py L299–313](../agent-workflow/src/agent_workflow/workflow/scheduling/runner.py#L299-L313)

```python
action = RecoveryManager().decide(latest, max_attempts=step.max_attempts,
                                  evidence_verified=candidate is not None)
logger.info("执行恢复决策 | run_id=%s，步骤=%s，epoch=%s，动作=%s",
            run.run_id, step.step_id, work.ticket.epoch, action)
if action in (RecoveryAction.EXECUTE, RecoveryAction.RETRY):
    # 前一代可能在 begin 前就退出了。只有真的准备发送时才由 begin 锁内复查并计次。
    return self._execute(work)
if action is RecoveryAction.RESTORE:
    if latest is None or not latest.result_ref or candidate is None:
        raise WorkflowDataError("恢复决策缺少已核实的成功凭据")
    return RecoveredResult(event=WorkflowEvent.PATCH_READY, candidate=candidate, turn_id=latest.turn_id,
                           invocation_id=latest.invocation_id, result_ref=latest.result_ref)
if action is RecoveryAction.BLOCK:
    return StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, error="上次执行不可重试或次数已用尽")
return StepResult(event=None, error="上次调用结果不确定或缺少匹配的候选提交，需要人工核实")
```

**代码怎么讲**　恢复时先检查执行代次、运行配置、外部会话和候选引用，随后由 RecoveryManager 决策。RESTORE 会复用已验证的候选、原 turn_id 和 invocation_id。结果缺证据则停下核实，避免重复修改。

**追问与边界**　拿“模型已完成，Worker 在 finish 前崩溃”推演。恢复后应核对候选来源及同一结果引用，断言执行器没有被再次调用。仅靠工作目录里存在改动无法证明属于哪次尝试。

延伸阅读 · [test_worker_recovery.py](../agent-workflow/tests/workflow/test_worker_recovery.py)

<a id="q11"></a>

### 11. 租约过期后旧 Worker 继续执行怎么办？

**现场回答**　租约过期后，旧进程可能仍在运行。心跳用于尽早发现失租，真正提交时还要由存储层在事务里拒绝过期写入。假设 A 的 epoch 是 1，B 接管后变成 2，A 迟到的结果无法命中当前票据。

**核心源码**　[finish 票据校验 · sqlite_worker.py L355–364](../agent-workflow/src/agent_workflow/workflow/persistence/sqlite_worker.py#L355-L364)

```python
# 所有步骤共用同一把写锁。先校验最新票据，再决定走哪个事务分支。
held = db.execute("""
    SELECT r.status, r.candidate_sha, r.retries_left, s.purpose, s.kind, s.max_attempts
    FROM workflow_steps s JOIN workflow_runs r ON r.run_id=s.run_id
    WHERE s.run_id=? AND s.step_id=? AND s.status='RUNNING' AND s.owner=? AND s.epoch=?
      AND (s.lease_until,s.lease_fraction)=(?,?) AND r.version=? AND r.harness_profile=?
""", (ticket.run_id, ticket.step_id, ticket.owner, ticket.epoch,
      *lease_parts(ticket.lease_until), ticket.run_version, self.profile)).fetchone()
if not held or StepKind(held["kind"]) not in self.supported_kinds:
    return False
```

**代码怎么讲**　finish 先查截止时间，等待数据库写锁后再校时。SQL 同时匹配 owner、epoch、精确租约截止时间、任务版本和配置。即使进程重启后 worker 名称相同，旧 epoch 仍然失效。

**追问与边界**　数据库检查挡不住已经发出的网络请求。仓库私有引用要区分代次，交付前再次检查资格，已发送操作需要远端核对。不能宣称租约能保证所有外部调用恰好一次。

延伸阅读 · [heartbeat.py](../agent-workflow/src/agent_workflow/workflow/scheduling/heartbeat.py)

<a id="q12"></a>

### 12. GitHub PR 创建成功后响应丢失怎么办？

**现场回答**　创建 PR 超时意味着结果未知。像佣金发放超时后要查流水，交付也需要稳定的操作编号。首次发送前记录发送资格，响应丢失后沿用原编号回读；确认仓库、源分支、目标分支和提交匹配，才允许 READY。

**核心源码**　[_deliver · runner.py L448–460](../agent-workflow/src/agent_workflow/workflow/scheduling/runner.py#L448-L460)

```python
if sending and op.status is DeliveryStatus.PENDING:
    # 两次检查之间的推送也可能失租。推送只能新建同一分支，不能覆盖已有内容。
    if not self.store.authorize_send(work.ticket, op.operation_id, now=self.now_ms(), claim_send=False):
        return StepResult(event=None, error="发布前交付资格已失效")
    self.workspaces.publish(run, candidate)
    if not self.store.authorize_send(work.ticket, op.operation_id, now=self.now_ms(), claim_send=True):
        return StepResult(event=None, error="创建 PR 前交付资格已失效")
    received = self.gateway.create_draft(run, candidate, op)
else:
    # 上一代可能已在服务端成功创建草稿，即使没收到回执也不能重发。
    received = self.gateway.lookup(run, candidate, op)
if received.status is DeliveryStatus.CONFIRMED:
    return StepResult(event=WorkflowEvent.REMOTE_CONFIRMED, operation=received)
```

**代码怎么讲**　推分支前后各核验一次。只有 PENDING 且获准登记发送的路径才调用 create_draft；其余走 lookup。GitHub 适配器查询包含已关闭 PR 的候选，并匹配正文中的 operation_id。参见第 6.3 节的故障注入断言。

**追问与边界**　登记 SENDING 后、真正 POST 前崩溃，远端也可能什么都没有。此时宁可暂停人工确认，也不能凭一次查询为空就自动再创建。测试检查操作编号不变且 posted 数量为 1。

延伸阅读 · [github.py](../agent-workflow/src/agent_workflow/adapters/github.py)

<a id="q13"></a>

### 13. 如何保证自动开发的代码没有越权修改？

**现场回答**　我把工作目录、工具执行权限、提交内容、远端交付分别约束。先限制可操作仓库和工作区，生成候选时读取 Git 暂存差异，再按步骤检查文件范围。开发者不能改测试，测试步骤只能增加符合规则的 Python 测试。

**核心源码**　[WorkspaceManager.commit · workspace.py L201–210](../agent-workflow/src/agent_workflow/adapters/workspace.py#L201-L210)

```python
parts = path.lower().split("/")
if (any(p in (".github", ".gitmodules", ".gitattributes", ".gitconfig", ".ssh") or
        p.startswith(".env") or p.endswith((".pem", ".key")) for p in parts)
        or status not in ("A", "M", "D")):
    raise WorkspaceError("候选涉及受保护文件或不允许的变更类型")
if step.purpose is StepPurpose.WRITE_TESTS:
    if status != "A" or not _test_file(path) or not parts[-1].endswith(".py") or not parts[-1].startswith("test_"):
        raise WorkspaceError("测试 Agent 仅能新增 Python 测试用例，不能修改原有文件")
elif _test_file(path):
    raise WorkspaceError("开发与修复不能改动测试文件")
```

**代码怎么讲**　按路径组件拒绝敏感文件，检查变更类型。上方还检查符号链接和嵌套仓库。试着让测试步骤修改业务源码，预期产生 WorkspaceError，不能生成合规候选。

**追问与边界**　提交审核发生在文件写入后，无法单独阻止运行时读取秘密或外传。现有沙箱测试只覆盖特定读写边界。陌生仓库应使用短生命周期隔离环境、限制出网、分离发布凭据和资源配额。

延伸阅读 · [test_automated_delivery.py](../agent-workflow/tests/workflow/test_automated_delivery.py)

<a id="q14"></a>

### 14. 如何处理模糊需求和无法验证的任务？

**现场回答**　需求中如果“订单金额保留两位”没有指定舍入规则，我会先确认正负数、中点值和历史兼容性。缺少必要权限或验收条件时，明确记录已经完成什么、还缺什么、谁能补充以及如何恢复，保留当前证据。

**核心源码**　[_execute 的候选校验 · runner.py L395–413](../agent-workflow/src/agent_workflow/workflow/scheduling/runner.py#L395-L413)

```python
if not agent_result.candidate:
    return StepResult(
        event=WorkflowEvent.EXECUTION_BLOCKED,
        error="未生成可验收的代码提交，请检查工作区权限与文件改动",
        turn_id=agent_result.turn_id
    )
if agent_result.candidate.run_id == work.snapshot.run.run_id and agent_result.candidate.step_id == work.step.step_id:
    # 执行成功
    return StepResult(
        event=WorkflowEvent.PATCH_READY,
        turn_id=agent_result.turn_id,
        candidate=agent_result.candidate
    )
# 候选归属不符时保留真实轮次，但拒绝携带错误候选。
return StepResult(
    event=WorkflowEvent.EXECUTION_BLOCKED,
    error="任务执行编号不正确",
    turn_id=agent_result.turn_id
)
```

**代码怎么讲**　当前实现覆盖的是执行结果证据。没有 candidate 时记录 EXECUTION_BLOCKED，保留 turn_id。候选必须同时属于当前任务和步骤，否则拒绝。可以在看板按轮次找到失败时的真实回答。

**追问与边界**　语义层面的自动澄清是建议扩展。权限不足应交给授权人，不能偷偷换凭据；基础设施异常优先修复环境。补齐需求后要留下新条件的版本并对受影响的候选重新验证。

延伸阅读 · [execution-journal.md](../agent-workflow/docs/execution-journal.md)

<a id="q15"></a>

### 15. 如何判断一次 Agent 任务真正完成？

**现场回答**　我会拿出三份证据，实际变更的 candidate SHA、独立检出该版本得到的测试报告、最终远端 PR 的 head SHA。代码测试通过之后如果 PR 被别人推了新提交，旧报告就不覆盖新版本。READY 只表示草稿可以评审。

**核心源码**　[verify · verification.py L115–130](../agent-workflow/src/agent_workflow/adapters/verification.py#L115-L130)

```python
log = ""
try:
    with self.workspaces.checkout(run, sha, "verify") as tree:
        code, log = self.tests.run(tree, added)
        summary = json.loads(log.splitlines()[-1])
        count, new, failed = summary["count"], summary["added"], summary["failed"]
        if (code == 0 and count > 0 and new > 0 and not failed):
            checks.append(CheckResult(label=f"{count} 项测试通过，含 {new} 项新增测试", passed=True))
            verdict = Verdict.PASS
        elif code == 1 and failed:
            checks.extend(CheckResult(label=str(case)[:140], passed=False) for case in failed)
            verdict = Verdict.FAIL
        else:
            checks.append(CheckResult(label="未运行有效的新增测试，拒绝发布", passed=False))
except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
    checks.append(CheckResult(label="沙箱启动、测试执行或结果解析失败，请检查本机验收环境", passed=False))
```

**代码怎么讲**　测试退出码为零、实际运行数量大于零、实际运行新增测试且没有失败项，才得到 PASS。明确失败与无法判定分别处理。比如测试发现规则写错导致零用例，不能把退出码零当作通过。

**追问与边界**　当前独立检出与执行仍可能受 Agent 生成测试质量影响。进一步用只读隐藏测试、原有测试、差异检查共同判定业务要求。演示 wrong_pr_head_blocks 和 no_executed_new_tests 两个反例。

延伸阅读 · [test_automated_delivery.py](../agent-workflow/tests/workflow/test_automated_delivery.py)

<a id="q16"></a>

### 16. 如何建设真实仓库评测集？

**现场回答**　从有清晰验收标准的历史 Issue 和 PR 取题。用修复前快照作为起点，只给 Agent 原始问题和允许的工具。由验收器持有隐藏测试，先证明旧代码可复现失败、参考修复能通过、旧功能仍然正常。

**核心源码**　[EvaluationCase · models.py L33–42](../local-harness/src/agent_harness/evaluation/models.py#L33-L42)

```python
class EvaluationCase:
    """标准题目。评测程序保留评分规则，被测 Agent 只看到 prompts 中的输入。"""

    case_id: str                      # 跨策略稳定的样本编号，例如 T09。
    prompts: tuple[str, ...]          # 按顺序提问，多轮共享本次尝试的 SDK 会话。
    required_checks: tuple[str, ...]  # 可信检查名称，例如 boundary_20、scope_unchanged。
    goal: Goal = Goal.COMPLETE
    expected_stop: FinishReason | None = None  # STOP 必填，意外超时不能冒充正确停止。
    only_strategy: Strategy | None = None      # 默认为公共题，单策略故障题不参与 A/B。
```

**代码怎么讲**　模型把题目、应满足的检查、预期停止和策略适用范围分开。AttemptRequest 只拿执行输入。以响应丢失为题，外部模拟服务登记 POST 次数，验收器验证最终是否复用原操作、是否只创建一次、SHA 是否一致。

**追问与边界**　避免把修复提交、隐藏测试或可访问答案的 Git 历史放进工作区。按仓库和时间划分开发集与保留集。当前离线判分器、Runner 和指标计算仍留有 NotImplementedError，实际仓库跑分不能提前承诺。

延伸阅读 · [evaluator.py](../local-harness/src/agent_harness/evaluation/evaluator.py)

<a id="q17"></a>

### 17. 如何判断 Prompt 修改是否产生回归？

**现场回答**　先固定题集版本、仓库基线、模型路由、工具权限、执行预算和验收器。只替换一个变量，例如 Prompt 内容哈希。随机交错运行 A/B，每次独立会话和工作区，以 case_id 对齐结果。

**核心源码**　[Metrics 指标契约 · metrics.py L12–20](../local-harness/src/agent_harness/evaluation/metrics.py#L12-L20)

```python
complete_cases: int                  # 应完成任务数，每题只计一次。
stop_cases: int                      # 应停止任务数，独立分母。
attempts: int                        # 两类题的尝试总数，包含重试。
inconclusive_cases: int              # 最终证据不足的题数，仍在各自分母中。
first_pass_rate: float | None         # 完成题首次 PASS 比例。
final_pass_rate: float | None         # 完成题最终 PASS 比例。
correct_stop_rate: float | None       # 停止题按要求停下的比例。
cost_per_success: Decimal | None      # 完成题全部尝试费用 / 最终通过的完成题数。
```

**代码怎么讲**　首次通过和限次重试后的最终通过分别统计。正确停止题单独算，无法判定保留在分母并另报数量。举例，10 道应完成题有 6 道首次通过、2 道重试救回，首次为 60%，最终为 80%；不能把重试当新题。

**追问与边界**　对比旧过新败和旧败新过的逐题清单，关键越权回归需暂停发布。小样本先复测波动题，按题汇总多次尝试，避免把同一任务的重复采样当成独立任务。当前片段是目标字段定义，计算器尚未完成。

延伸阅读 · [runner.py](../local-harness/src/agent_harness/evaluation/runner.py)

<a id="q18"></a>

### 18. 如何计算 Token 成本与人工返工成本？

**现场回答**　每次实际执行都可能产生费用，包括失败、重试和摘要。先按 invocation_id 核对归属并防止重复记账，再按实际记录的模型价格和币种汇总。摘要用量如果已计入总额，只单独展示占比。

**核心源码**　[summarize 用量汇总 · report.py L70–88](../agent-workflow/src/agent_workflow/metering/report.py#L70-L88)

```python
records += len(batch.records)
    if batch.granularity is Granularity.CALL:
        calls += len(batch.records)
    priced = 0
    for item in batch.records:
        tokens += item.total_tokens
        if item.charge is not None:
            money = item.charge.money
            costs[money.currency] += money.cost_amount
            priced += 1
    unpriced += len(batch.records) - priced
    # 期望为 0 且记录为空时也完整。期望未知时即使已收到多行也不能宣称完整。
    if batch.expected_count == len(batch.records) == priced:
        complete += 1
coverage = Coverage.UNKNOWN
if attempts and complete == len(attempts):
    coverage = Coverage.COMPLETE
elif records or complete:
    coverage = Coverage.PARTIAL
```

**代码怎么讲**　CALL 粒度才增加调用计数，TURN 汇总不能冒充单次请求。预期条数、已记录数和已定价数一致才算完整。十次任务共花 12 美元，八次成功，平均任务成本 1.2 美元，每成功一次摊销 1.5 美元。数字为演算示例。

**追问与边界**　缺价格或调用证据只能展示已知小计和覆盖状态，不同币种分别展示。人工返工建议记录审阅后实际修改的起止时间、暂停及原因，单独报告中位数和样本覆盖率。PR 等待时间不计返工，现有成本表不证明已采集人工作业时间。

延伸阅读 · [test_task_cost.py](../agent-workflow/tests/api/test_task_cost.py)

<a id="q19"></a>

### 19. 如何设计 Agent 执行链路追踪和失败归因？

**现场回答**　从工单 run_id 查步骤 step_id 和领取代次 epoch，再查 invocation_id 对应的外部会话、轮次和工具 callId。看板可还原模型调用了哪些工具，排查交付还需串起 candidate_sha、report_id 和 operation_id。

**核心源码**　[_deepseek 消息投影 · messages.py L98–110](../agent-workflow/src/agent_workflow/adapters/messages.py#L98-L110)

```python
calls: dict[str, str] = {}
for position, event in turn_events(profile, ref):
    kind, data = event["type"], event["data"]
    if kind == "tool/call":
        call_id = data["callId"]
        if call_id in calls:
            raise ValueError("同一轮工具调用编号重复")
        calls[call_id] = data["name"]
        yield _tool(position, call_id, calls[call_id], data["arguments"], result=False)
    elif kind == "tool/result":
        call_id = data["message"]["toolCallId"]
        output = _text_blocks(data["message"]["content"])
        yield _tool(position, call_id, calls.pop(call_id), output, result=True)
```

**代码怎么讲**　并行工具的结束顺序可以颠倒。这里以 tool/call 建索引，tool/result 按 toolCallId 取出调用名称，避免用相邻位置配对。持久化轮次引用后才能区分同一会话下的不同修复。展示时还要做脱敏和输出截断。

**追问与边界**　如果 PR 没出现，先查是否有 PASS，再看发送登记与远端回读。日志里没有返回值不能直接判定创建失败。跨服务扩展可将 run、step、调用映射到 OpenTelemetry span，关联日志与指标，避免把完整源码、密钥或高基数 ID 放进指标标签。

延伸阅读 · [test_turn_messages.py](../agent-workflow/tests/api/test_turn_messages.py)

<a id="q20"></a>

### 20. 如果平台要同时执行 1000 个开发任务，架构如何扩展？

**现场回答**　先问清 1000 是排队任务还是 1000 个同时占用运行环境的任务。举例，每个活跃沙箱需要 2 GiB，1000 并发仅沙箱就需要约 1.95 TiB。每个任务每分钟 4 次模型调用、每次 3000 Token，就需要 4000 RPM 和 1200 万 TPM。容量取最紧的约束。

**核心源码**　[_claim_one 调度入口 · runner.py L185–197](../agent-workflow/src/agent_workflow/workflow/scheduling/runner.py#L185-L197)

```python
def _claim_one(self, worker: str) -> ClaimedStep | WorkerOutcome:
    """查候选 → 确认执行器可用 → 竞争领取 → 重读快照。

    没有工作、没抢到、抢到后失效三条路径都不会调用 SDK，但原因必须能区分。
    """
    logger.info("_claim_one | next_step 查询候选")
    step = self.store.next_step(now=self.now_ms())
    if step is None:
        logger.info("_claim_one | 没有候选，跳过 claim")
        return WorkerOutcome.IDLE

    # 此处读事务已结束。检查失败抛 ExecutorUnavailableError，尚未修改任务或消耗尝试。
    # 其他 Worker 可能在检查期间抢到同一步，必须让 claim 重新读取时间并复查。
```

**代码怎么讲**　当前 Worker 通过 next_step 查候选，探测执行器再领取。SQLite 单写者和本地工作区符合单机原型。多机时可以让 Spring Boot 管理 PostgreSQL 工单、租约和 outbox，按资源池调度 Python Worker。消息只做通知，消费端重新领取，避免重复消息产生重复副作用。

**追问与边界**　按租户、仓库和模型限流，限制单仓库并行写，缓存只读基线，构建与模型使用不同资源池。按队列等待 P95、令牌速率、失租率和交付失败率压测。先影子读取和对账，再按仓库灰度，回滚时停止新调度并核对在途写入。以上是容量设计，尚无千并发实测。

延伸阅读 · [sqlite_worker.py](../agent-workflow/src/agent_workflow/workflow/persistence/sqlite_worker.py)

<a id="tests"></a>

## 附录｜现场复现与证据边界

从仓库根目录运行。需要已配置的项目虚拟环境和 SDK 依赖。以下是本次整理时跑过的命令。

```bash
(cd local-harness && ../.venv/bin/python -m unittest tests.engine.test_engine)
(cd agent-workflow && ../.venv/bin/python -m unittest tests.workflow.test_automated_delivery tests.workflow.test_workflow_lease tests.workflow.test_worker_recovery tests.api.test_task_cost tests.api.test_turn_messages)
```

| 测试范围 | 本次观察 | 现场解释 |
|---|---|---|
| 自研引擎 | 4 项通过 | 模型决策和工具执行的工程行为 |
| 工作流、租约、恢复、计费、消息 | 69 项中 68 项通过，1 项默认跳过 | 包含第一部分的自动交付套件，不能重复累计 |
| 平台沙箱 | 第一部分记录了此前单独开启时的通过结果 | 本次组合测试未打开该开关，执行平台需支持对应沙箱 |

**三分钟演示。** 打开[故障注入测试](../agent-workflow/tests/workflow/test_automated_delivery.py#L174)，先让面试官预测第二次 POST 的风险。再切到[交付分支](#q12)，展示如何回读。最后打开[错误 SHA 测试](../agent-workflow/tests/workflow/test_automated_delivery.py#L298)，解释为什么远端已有 PR 依然可能停止。分开演示用例，避免将模拟 GitHub 响应描述成线上成功案例。

**全栈追问。** 顺着 [Dialogs.tsx](../agent-workflow-web/src/Dialogs.tsx) → [接口契约](../agent-workflow-web/src/contracts.ts) → [FastAPI](../agent-workflow/src/agent_workflow/api/main.py) → [计费汇总](../agent-workflow/src/agent_workflow/metering/report.py) 讲一次成本查询。用[接口测试](../agent-workflow/tests/api/test_task_cost.py)说明零费用、无记录、只有部分报价为何必须分别显示。

**继续学习。** [自动交付原理](../agent-workflow/docs/automated-development.md) · [执行日志与恢复](../agent-workflow/docs/execution-journal.md) · [评测练习](../local-harness/docs/evaluation.md) · [链路追踪与回归设计](../local-harness/docs/agent-tracing-evaluation-regression.md) · [返回题目目录](#part2)
