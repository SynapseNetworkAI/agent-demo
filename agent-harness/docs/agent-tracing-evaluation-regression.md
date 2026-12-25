# Agent 执行链路追踪、评测与回归方案

[Agent 循环](agent-loop.md) · [上下文管理](context-manager.md) · [工具路由](deepseek-harness-tool-routing.md) · [直接开始实现](#section-19)

> 第 1–6 节解读 DeepSeek Harness 的执行轨迹。第 7–22 节提供 agent-harness 的评测与回归设计。代码片段用于学习，示例数据和准入阈值用于演示。

## 学习目录

**执行轨迹与展示**

- [一、整体架构](#section-1)
- [二、先理解 Agent 的执行层级](#section-2)
- [三、DeepSeek Harness 核心源码分析](#section-3)
- [四、如何记录工具之间的调用关系？](#section-4)
- [五、事件是如何持久化的？](#section-5)
- [六、Trajectory 前端是如何展示的？](#section-6)

**评测架构与独立验收**

- [七、为什么 Agent 需要评测和回归？](#section-7)
- [八、Agent 评测系统整体架构](#section-8)
- [九、第一步：建设真实仓库任务评估集](#section-9)
- [十、第二步：Agent 版本管理](#section-10)
- [十一、第三步：在独立 Sandbox 中执行任务](#section-11)
- [十二、第四步：独立验收 Agent 是否真的完成任务](#section-12)

**数据、指标和回归分析**

- [十三、第五步：数据库如何设计？](#section-13)
- [十四、第六步：如何设计 Agent 核心评测指标？](#section-14)
- [十五、第七步：如何实现回归测试？](#section-15)
- [十六、如何自动判断是否允许发布？](#section-16)
- [十七、如何利用链路追踪定位高频失败？](#section-17)
- [十八、Agent 评测平台应该如何展示？](#section-18)

**项目落地与学习顺序**

- [十九、结合你当前的 agent-harness 项目，应该怎么落地？](#section-19)
- [二十、建议你的技术选型](#section-20)
- [二十一、推荐的学习和开发顺序](#section-21)
- [二十二、总结](#section-22)

---

DeepSeek Harness 的设计很值得学习，尤其适合你现在正在开发的 `agent-harness` 项目。

我查看了你提供的 GitHub 仓库，基于 `master` 分支提交 [e018ed8](https://github.com/deepseek-ai/deepseek-harness/tree/e018ed8b99eca2bef24dcd5299146e4e9ab002c4) 的源码进行分析。

它的 Agent 执行链路追踪，核心采用的是 **Event Sourcing（事件溯源）+ Session（会话）+ Projection（事件投影）+ Trajectory（执行轨迹）**。

而你想建设的 Agent 评测与回归系统，可以在这个基础上增加独立的任务执行、验收、指标分析和版本对比能力。

我分成两部分讲解：

- **第一部分**：DeepSeek Harness 已经实现的执行链路追踪和展示。
- **第二部分**：如何设计一套企业级 Agent 评测与回归系统。

---

## 第一部分：DeepSeek Harness 如何实现 Agent 链路追踪

<a id="section-1"></a>

### 一、整体架构

传统 Java 微服务一般通过 SkyWalking、OpenTelemetry、TraceId、SpanId 追踪请求。

Agent 有一些额外的特点：

- 一次用户请求可能调用多次大模型。
- 一次模型请求可能产生多个工具调用。
- 工具内部可以继续调用其他工具。
- 上下文可能被压缩。
- 模型可能重试。
- Agent 可能创建子 Agent。
- 用户可以在执行过程中追加指令。
- 每次模型请求都会产生 Token 成本。

因此，Agent 需要记录完整的业务执行过程。

DeepSeek Harness 的核心架构可以归纳为：

```mermaid
flowchart TB
    U["用户输入"] --> A["Agent Loop"]

    A --> C["Context Manager<br/>上下文组装"]
    C --> M["LLM<br/>模型推理"]
    M --> D{"执行决策"}

    D -->|工具调用| T["Tool Executor"]
    T --> A

    D -->|最终回答| R["Final Answer"]

    A -.->|turn / step 事件| S
    C -.->|上下文事件| S
    M -.->|模型请求和响应| S
    T -.->|工具调用和结果| S
    R -.->|结束事件| S

    S["Session<br/>Append-only Event Log"]

    S --> P["Persistence<br/>SQLite / JSONL"]
    S --> V["Projection<br/>事件投影"]

    V --> H["模型有效上下文"]
    V --> CHAT["Chat<br/>聊天视图"]
    V --> TR["Trajectory<br/>执行轨迹"]
    V --> MET["Usage<br/>Token 用量"]

    style S fill:#dbeafe,stroke:#2563eb
    style TR fill:#dcfce7,stroke:#16a34a
    style P fill:#fef3c7,stroke:#d97706
```

最核心的思想是：

**Agent 每发生一个重要动作，就向 Session 追加一个结构化事件。其他模块根据这些事件还原自己需要的数据。**

这和我们前面讨论的 Kafka 消息日志有一些相似之处。

```text
Kafka

Partition Log
    ├── Consumer Group A
    ├── Consumer Group B
    └── Consumer Group C


Agent

Session Event Log
    ├── Chat Projection
    ├── Trajectory Projection
    ├── Context Projection
    └── Metrics Projection
```

这里是设计思想上的类比，DeepSeek Harness 的这部分实现不依赖 Kafka。

---

<a id="section-2"></a>

### 二、先理解 Agent 的执行层级

DeepSeek Harness 中需要重点理解以下几个概念。

| 概念 | 含义 | 示例 |
|---|---|---|
| Session | 一次持续会话 | 用户与 Agent 的整个聊天窗口 |
| Turn | 一轮用户任务 | 帮我修复登录接口 |
| Step | 一次 Agent 决策步骤 | 判断是否需要读取文件 |
| Request | 一次模型请求 | 调用 DeepSeek API |
| Tool Call | 一次工具调用 | read_file |
| Event | 执行过程中产生的事件 | tool/call、tool/result |
| Trajectory | 从事件重建的执行轨迹 | 展示完整执行过程 |

#### 2.1 举个真实开发场景

用户输入：

> 帮我修复 Java 项目中用户登录失败的问题，并运行单元测试。

Agent 的执行过程可能如下：

```text
Session: S001
│
├── Turn 1：修复登录失败问题
│   │
│   ├── Step 1
│   │   ├── LLM Request
│   │   └── Tool: search_files
│   │
│   ├── Step 2
│   │   ├── LLM Request
│   │   ├── Tool: read_file(LoginService.java)
│   │   └── Tool: read_file(UserMapper.java)
│   │
│   ├── Step 3
│   │   ├── LLM Request
│   │   └── Tool: edit_file(LoginService.java)
│   │
│   ├── Step 4
│   │   ├── LLM Request
│   │   └── Tool: bash(mvn test)
│   │
│   └── Step 5
│       ├── LLM Request
│       └── Final Answer
│
└── Turn 2：请解释刚才为什么这样修改
    └── Step 1
        ├── LLM Request
        └── Final Answer
```

其中 Step 和模型请求不一定严格一一对应，例如模型请求失败重试时，一个 Step 内可能发生多次尝试。

---

<a id="section-3"></a>

### 三、DeepSeek Harness 核心源码分析

建议你重点阅读以下源码。

| 模块 | 源码 | 职责 |
|---|---|---|
| Agent Loop | [agent.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/agent-loop/src/agent.ts) | Agent 执行循环 |
| Session | [session.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/session/src/session.ts) | 事件追加、日志管理 |
| Event Types | [types.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/session/src/types.ts) | 事件数据结构 |
| Tool Executor | [batch.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/tools/src/batch.ts) | 工具调用与结果记录 |
| Session Store | [中文设计文档](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/session-store/README.zh.md) | 事件存储及历史重建 |
| Trajectory | [中文设计文档](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/client/ui-trajectory/README.zh.md) | 执行轨迹展示 |
| Trajectory View | [TrajectoryView.tsx](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/client/ui-trajectory/src/client/TrajectoryView.tsx) | React 展示组件 |

#### 3.1 Agent Loop 中埋点

在 `agent.ts` 中可以看到下面这些实际源码调用。

##### 开始一轮任务

```typescript
this.session.append('turn/start', { turn })
```

##### 开始一个执行步骤

```typescript
this.session.append('step/start', { turn, step })
```

##### 记录工具执行结果

```typescript
this.session.append('tool/result', event.data, {
    // ...
})
```

##### 结束一个执行步骤

```typescript
this.session.append('step/end', { turn, step })
```

##### 结束整个任务

```typescript
this.session.append('turn/end', {
    turn,
    reason: turnEnds!
})
```

源码位置：[agent.ts 第 329～415 行](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/agent-loop/src/agent.ts#L329-L415)。

可以将它简化理解为下面的 Python 实现。

```python
def run_agent(prompt, session):

    turn_id = uuid4().hex

    session.append("turn/start", {
        "turn": turn_id
    })

    reason = "error"

    try:

        for step in range(20):

            session.append("step/start", {
                "turn": turn_id,
                "step": step
            })

            try:

                context = build_context(session)

                response = model.decide(context)

                if response.is_final:

                    reason = "completed"

                    return response.content

                execute_tools(response.tool_calls)

            finally:

                session.append("step/end", {
                    "turn": turn_id,
                    "step": step
                })

        reason = "max_steps"

    finally:

        session.append("turn/end", {
            "turn": turn_id,
            "reason": reason
        })
```

这是原理示例，实际 Harness 使用 TypeScript，包含更复杂的中断、重试、流式响应和生命周期管理。

---

<a id="section-4"></a>

### 四、如何记录工具之间的调用关系？

这是链路追踪中十分关键的部分。

如果只记录：

```text
调用工具 read_file
调用工具 read_file
工具执行成功
工具执行失败
```

那么当多个工具并发执行时，无法知道哪个工具执行成功、哪个失败。

DeepSeek Harness 通过事件序号和调用 ID 建立对应关系。

#### 4.1 工具开始执行

`packages/core/tools/src/batch.ts` 中的实际代码：

```typescript
return agent!.session.append('tool/call', {
    turn,
    step,
    callId: block.id,
    name: block.name,
    arguments: block.arguments,
}).seq
```

重点关注两个字段：

```typescript
callId: block.id
```

以及：

```typescript
.seq
```

追加工具调用事件后，会得到该事件的序号。

#### 4.2 工具执行完成

工具结果事件会引用前面工具调用事件的序号。

```typescript
agent!.session.append('tool/result', {
    turn,
    step,
    message: createToolResultMessage({
        callId: block.id,
        content: result.content,
        isError: result.isError
    }),
}, {
    surfaceOp: 'append',
    sourceEventSeqs: [callSeq!],
})
```

这里省略了部分错误信息和元数据字段。

核心字段：

```typescript
sourceEventSeqs: [callSeq!]
```

它就相当于给执行结果建立了一个指向原始调用事件的关联关系。

源码：[batch.ts 第 242～260 行](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/tools/src/batch.ts#L242-L260)。

#### 4.3 实际事件存储示例

以下是一份简化的示例数据。

| seq | event_type | turn | step | call_id | source_seq |
|---:|---|---:|---:|---|---:|
| 1 | turn/start | 1 | - | - | - |
| 2 | step/start | 1 | 1 | - | - |
| 3 | request/context | 1 | 1 | - | - |
| 4 | assistant/message | 1 | 1 | - | - |
| 5 | tool/call | 1 | 1 | call_A | - |
| 6 | tool/call | 1 | 1 | call_B | - |
| 7 | tool/result | 1 | 1 | call_B | 6 |
| 8 | tool/result | 1 | 1 | call_A | 5 |
| 9 | step/end | 1 | 1 | - | - |
| 10 | turn/end | 1 | - | - | - |

注意事件 7 和事件 8。

工具 B 比工具 A 晚开始，却更早结束，依然可以通过事件关联正确还原调用关系。

```mermaid
flowchart LR
    S["Step 1"] --> A["seq 5<br/>Tool A"]
    S --> B["seq 6<br/>Tool B"]

    A --> AR["seq 8<br/>Tool A Result<br/>source_seq=5"]
    B --> BR["seq 7<br/>Tool B Result<br/>source_seq=6"]

    AR --> E["Step End"]
    BR --> E

    style A fill:#dbeafe,stroke:#2563eb
    style AR fill:#dbeafe,stroke:#2563eb
    style B fill:#dcfce7,stroke:#16a34a
    style BR fill:#dcfce7,stroke:#16a34a
```

这也解释了为什么执行轨迹能够展示并发工具、嵌套工具及其耗时。

---

<a id="section-5"></a>

### 五、事件是如何持久化的？

DeepSeek Harness 的 Session 采用仅追加的事件日志。

官方仓库提供了内存会话存储及可选的持久化实现，包括 JSONL 和 SQLite。

一个重要设计是，**原始事件日志和当前有效上下文分开管理。**

假设：

```text
原始历史消息：100 条
```

发生上下文压缩之后：

```text
Session 原始日志

Event 1
Event 2
...
Event 100
Event 101：执行压缩
Event 102：压缩摘要
Event 103：继续请求模型
```

模型实际看到的可能是：

```text
System Prompt
压缩摘要
最近的 10 条消息
当前用户请求
```

但是历史执行过程依然可以从 Session 中查看。

这对评测很重要，因为你需要知道：

- 模型当时看到了哪些信息？
- 为什么没有读取某个文件？
- 上下文压缩是否丢掉了关键约束？
- 哪一步开始重复调用工具？
- 哪次请求消耗了大量 Token？

相关设计可以查看 [Session Store 官方说明](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/session-store/README.zh.md)。

---

<a id="section-6"></a>

### 六、Trajectory 前端是如何展示的？

DeepSeek Harness 使用了事件投影的设计。

Projection 可以理解成：

> 从原始事件日志计算出一个适合特定业务场景的数据视图。

同一份数据可以生成多个不同的展示结果。

```mermaid
flowchart LR
    E[("Session<br/>Event Log")]

    E --> A["Chat Projection"]
    E --> B["Trajectory Projection"]
    E --> C["Context Projection"]
    E --> D["Usage Projection"]

    A --> A1["用户对话<br/>最终回答"]
    B --> B1["执行时间线<br/>工具调用树"]
    C --> C1["下一轮模型输入"]
    D --> D1["Token 和用量统计"]

    style E fill:#dbeafe,stroke:#2563eb
    style B1 fill:#dcfce7,stroke:#16a34a
```

例如下面这一组事件：

```json
[
  {
    "seq": 10,
    "type": "tool/call",
    "time": 1000,
    "data": {
      "callId": "call_001",
      "name": "read_file",
      "arguments": {
        "path": "LoginService.java"
      }
    }
  },
  {
    "seq": 11,
    "type": "tool/result",
    "time": 1250,
    "sourceEventSeqs": [10],
    "data": {
      "callId": "call_001",
      "isError": false
    }
  }
]
```

经过 Projection 计算后，得到：

```json
{
  "name": "read_file",
  "status": "SUCCESS",
  "startTime": 1000,
  "endTime": 1250,
  "durationMs": 250,
  "input": {
    "path": "LoginService.java"
  }
}
```

#### 6.1 自己实现一个简单的 Projection

```python
class TrajectoryProjection:

    def __init__(self):
        self.tools = {}

    def apply(self, event):

        if event.type == "tool/call":

            self.tools[event.seq] = {
                "name": event.data["name"],
                "input": event.data["arguments"],
                "start_time": event.time,
                "status": "RUNNING"
            }

        elif event.type == "tool/result":

            source_seq = event.source_event_seqs[0]

            tool = self.tools[source_seq]

            tool["end_time"] = event.time

            tool["duration_ms"] = (
                event.time - tool["start_time"]
            )

            tool["status"] = (
                "FAILED"
                if event.data["isError"]
                else "SUCCESS"
            )

            tool["output"] = event.data.get("content")
```

实际系统还要处理分页、取消、事件缺失、异常中断及嵌套工具。

#### 6.2 最终展示效果

下面是根据其交互设计绘制的示意图，数据为演示数据。

```text
┌──────────────────────────────────────────────────────────────────┐
│ Agent Trajectory                                      COMPLETED  │
│                                                                  │
│ Duration  18.6s    Tokens  23,580    Tools  5    Steps  4         │
├──────────────────────────────────────────────────────────────────┤
│                                                                  │
│ Turn 1    修复登录接口异常                                       │
│                                                                  │
│ Step 1                                                           │
│   LLM       ████████████                          2.3s    3210    │
│   search                ██                        0.3s       -    │
│                                                                  │
│ Step 2                                                           │
│   LLM                    ██████████               2.1s    4560    │
│   read_file                        ███            0.5s       -    │
│   read_file                        ██             0.3s       -    │
│                                                                  │
│ Step 3                                                           │
│   LLM                                 ████████    1.8s    7020    │
│   edit_file                                   ██  0.4s       -    │
│                                                                  │
│ Step 4                                                           │
│   LLM                                             2.4s    8790    │
│   bash                                            8.8s       -    │
│                                                                  │
├──────────────────────────────────────────────────────────────────┤
│ Selected Tool: read_file                                        │
│ Input  | Output | Timing | Metadata                             │
│                                                                  │
│ {"path": "LoginService.java"}                                    │
└──────────────────────────────────────────────────────────────────┘
```

官方 Trajectory 实现支持按 Turn 和 Step 分组、时间概览、嵌套调用、检查输入输出、Token 用量、历史分页及可见区域渲染。

核心源码：

- [trajectory-tool-definition.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/client/ui-trajectory/src/client/trajectory-tool-definition.ts)
- [trajectory-event-projection.ts](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/client/ui-trajectory/src/client/trajectory-event-projection.ts)
- [TrajectoryView.tsx](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/client/ui-trajectory/src/client/TrajectoryView.tsx)

---

## 第二部分：如何实现 Agent 评测与回归系统

DeepSeek Harness 已经提供了很好的执行记录基础。

它的 [BENCHMARK.md](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/BENCHMARK.md) 也提到了使用 Python SDK、独立工作区和独立 Session ID 运行基准任务。

但你提出的真实仓库评估集、人工返工时间、版本对比和发布准入等需求，还需要额外设计。

**以下是我建议你建设的评测系统架构，并非 DeepSeek Harness 已经完整提供的功能。**

---

<a id="section-7"></a>

### 七、为什么 Agent 需要评测和回归？

传统程序通常具有确定性。

```java
assertEquals(4, add(2, 2));
```

Agent 则可能在输入相同的情况下产生不同的执行路径。

例如修改了 System Prompt：

```text
V1：修改代码之前，请先读取相关文件。

V2：优先快速完成任务，减少不必要的工具调用。
```

V2 可能出现：

- Token 消耗下降 30%。
- 执行时间下降 20%。
- 工具调用减少 40%。
- 任务成功率从 85% 下降到 65%。

也可能产生相反的效果。

如果没有固定的评估任务集，就很难判断一次优化究竟有没有效果。

因此需要构建一个类似软件工程 CI/CD 的评测流程。

```text
传统软件开发

修改代码 → 单元测试 → 集成测试 → 发布


Agent 开发

修改 Agent 策略
    ↓
运行固定任务集
    ↓
独立验收
    ↓
与历史基线对比
    ↓
判断是否允许发布
```

---

<a id="section-8"></a>

### 八、Agent 评测系统整体架构

```mermaid
flowchart TB
    DEV["开发者修改 Agent"] --> GIT["Git / CI"]

    GIT --> V["Agent Version Registry<br/>版本注册"]
    V --> P["Prompt"]
    V --> C["Context Strategy"]
    V --> S["Skills"]
    V --> T["Tool Strategy"]
    V --> M["Model Config"]

    V --> O["Evaluation Orchestrator<br/>评测调度器"]

    DATA[("Dataset<br/>真实仓库任务集")] --> O

    O --> W1["Worker 1"]
    O --> W2["Worker 2"]
    O --> W3["Worker 3"]

    W1 --> SB1["Sandbox 1"]
    W2 --> SB2["Sandbox 2"]
    W3 --> SB3["Sandbox 3"]

    SB1 --> AG["Agent Runtime"]
    SB2 --> AG
    SB3 --> AG

    AG --> TRACE[("Trace Store<br/>执行事件")]
    AG --> PATCH["Git Diff / Patch"]

    PATCH --> EV["Independent Evaluator<br/>独立验收器"]

    EV --> UT["隐藏测试"]
    EV --> IT["集成测试"]
    EV --> RULE["业务规则"]
    EV --> HUMAN["人工审核"]

    UT --> RES
    IT --> RES
    RULE --> RES
    HUMAN --> RES

    RES[("Evaluation Results")]

    TRACE --> MET["Metrics Engine<br/>指标计算"]
    RES --> MET

    BASE[("历史基线")] --> CMP["Regression Comparator"]
    MET --> CMP

    CMP --> DASH["评测 Dashboard"]
    CMP --> GATE{"发布准入"}

    GATE -->|通过| RELEASE["发布"]
    GATE -->|失败| FAIL["分析失败轨迹"]

    FAIL --> DEV

    style O fill:#dbeafe,stroke:#2563eb
    style EV fill:#dcfce7,stroke:#16a34a
    style CMP fill:#fef3c7,stroke:#d97706
    style FAIL fill:#fee2e2,stroke:#dc2626
```

我建议拆分成八个核心模块。

| 模块 | 职责 |
|---|---|
| Dataset | 管理真实任务及验收标准 |
| Version Registry | 管理 Agent 版本和配置 |
| Orchestrator | 调度评测任务 |
| Sandbox | 隔离执行环境 |
| Trace Store | 保存 Agent 执行过程 |
| Evaluator | 独立判断任务是否完成 |
| Metrics Engine | 计算成功率、成本、耗时等指标 |
| Regression Gate | 基线比较及发布准入 |

---

<a id="section-9"></a>

### 九、第一步：建设真实仓库任务评估集

这是整套评测系统最重要的部分。

假设你有一个 Java 电商系统，可以从过去真实发生的 Bug 和需求中提取任务。

#### 9.1 评测任务示例

| Task ID | 任务 | 类型 | 难度 |
|---|---|---|---|
| T001 | 修复订单重复扣款 | Bug 修复 | 高 |
| T002 | 解决 Redis 缓存穿透 | Bug 修复 | 中 |
| T003 | 实现订单分页查询 | 功能开发 | 低 |
| T004 | 增加接口幂等控制 | 功能开发 | 中 |
| T005 | 优化 MySQL 慢查询 | 性能优化 | 高 |
| T006 | 修复多线程库存超卖 | 并发问题 | 高 |
| T007 | 补充缺失单元测试 | 测试开发 | 中 |
| T008 | 重构支付模块 | 重构 | 高 |
| T009 | 修复 Kafka 重复消费 | 消息队列 | 高 |
| T010 | 分析项目启动失败 | 故障排查 | 中 |

#### 9.2 怎样从真实 Git 仓库提取任务？

假设 Git 历史如下：

```text
Commit A ── Commit B ── Commit C ── Commit D
                ↑            ↑
              存在 Bug      已修复 Bug
```

那么：

```text
Commit B = Agent 的初始代码环境
Commit C = 已知的人类修复结果
Issue    = Agent 的任务描述
Test     = 独立验收用例
```

```mermaid
flowchart LR
    A["历史 Issue / PR"] --> B["提取需求描述"]
    A --> C["提取修复前 Commit"]
    A --> D["提取验收测试"]
    A --> E["保留人类参考 Patch"]

    B --> F["Evaluation Task"]
    C --> F
    D --> F
    E --> F

    F --> G[("评估数据集")]

    style F fill:#dbeafe,stroke:#2563eb
```

人类参考 Patch 用于分析和校准评测，不要求 Agent 生成完全相同的代码。

#### 9.3 任务定义 YAML

建议每个任务都有独立的定义文件。

```yaml
task_id: JAVA-ORDER-001

name: 修复订单重复扣款

category: bugfix

difficulty: hard

repository:
  url: company/order-service
  base_commit: abc123
  reference_commit: def456

environment:
  image: java21-maven-eval:v1
  java_version: 21

prompt: |
  订单支付接口在重复接收到支付回调时，
  会导致用户余额被重复扣减。

  请修复该问题，并保证并发请求下的幂等性。

limits:
  max_steps: 30
  max_tokens: 100000
  timeout_seconds: 600

evaluation:
  evaluator_id: order-payment-v1

  checks:
    - compile
    - existing_tests
    - duplicate_payment_test
    - concurrent_payment_test
    - balance_consistency_test

tags:
  - java
  - payment
  - concurrency
```

以上仓库和提交信息都是示例。

实际执行时，Agent 只接收任务描述、初始代码和允许使用的工具。

以下内容不应该暴露给 Agent：

- 隐藏验收用例。
- 参考答案。
- 修复后的 Git 提交对象。
- 评测器内部代码。
- 评测数据库的写入权限。

否则容易发生评测数据泄露。

---

<a id="section-10"></a>

### 十、第二步：Agent 版本管理

你提出的要求包括：

> 对提示词、上下文策略、技能及执行策略做版本管理和变更验证。

建议把影响 Agent 行为的配置统一固化成一份版本清单。

#### 10.1 Agent Version Manifest

```yaml
agent_version: v1.2.0

engine:
  git_commit: 82ac13e

model:
  provider: deepseek
  model_id: configured-model
  temperature: 0.1

prompt:
  version: v3
  sha256: prompt-content-hash

context:
  strategy: incremental_summary
  version: v2
  max_tokens: 64000
  compact_threshold: 0.8

skills:
  - name: java-development
    version: v1.3
    sha256: skill-content-hash

  - name: code-review
    version: v1.1
    sha256: review-content-hash

execution:
  max_steps: 30
  parallel_tools: true
  max_retries: 2

tools:
  registry_version: v2
```

为什么需要这样做？

假设你只记录：

```text
Agent Version = 1.2
```

但是没有记录模型版本、Prompt、Skill、工具定义。

两个月后你发现任务通过率下降，就很难复现当时的环境。

完整的版本关系应该是：

```mermaid
flowchart TB
    V["Agent Version v1.2.0"]

    V --> A["Engine Commit"]
    V --> B["Prompt Hash"]
    V --> C["Context Strategy"]
    V --> D["Skill Hash"]
    V --> E["Tool Schema"]
    V --> F["Model Config"]
    V --> G["Execution Policy"]

    V --> H["Evaluation Run"]

    I["Dataset Version"] --> H
    J["Evaluator Version"] --> H
    K["Environment Digest"] --> H

    style V fill:#dbeafe,stroke:#2563eb
    style H fill:#dcfce7,stroke:#16a34a
```

还要注意，第三方模型提供商可能更新同名模型。即使所有本地配置都固定，也不一定能够实现完全确定性的复现。

---

<a id="section-11"></a>

### 十一、第三步：在独立 Sandbox 中执行任务

假设一个评测集有 100 个任务，同时需要对比两个 Agent 版本。

```text
100 个任务 × 2 个版本 × 每个任务运行 3 次

= 600 次独立 Agent 执行
```

每次执行都必须保证环境隔离。

#### 11.1 Sandbox 架构

```mermaid
flowchart TB
    O["Evaluation Scheduler"]

    O --> A["Task 001 / V1"]
    O --> B["Task 001 / V2"]
    O --> C["Task 002 / V1"]
    O --> D["Task 002 / V2"]

    A --> S1["独立容器 1<br/>独立 Workspace<br/>独立 Session"]
    B --> S2["独立容器 2<br/>独立 Workspace<br/>独立 Session"]
    C --> S3["独立容器 3<br/>独立 Workspace<br/>独立 Session"]
    D --> S4["独立容器 4<br/>独立 Workspace<br/>独立 Session"]

    S1 --> R[("评测结果")]
    S2 --> R
    S3 --> R
    S4 --> R
```

每个 Sandbox 需要独立：

- 文件系统。
- Git 初始快照。
- Agent Session。
- 临时数据库。
- 环境变量。
- 资源限制。
- 执行超时。
- 网络访问权限。

可以允许只读共享依赖缓存，但要避免不同运行之间发生相互污染。

#### 11.2 评测调度核心代码

下面使用 Python 示例，方便直接对应你现在的 `agent-harness` 项目。

```python
class EvaluationRunner:

    def run(self, task, agent_version):

        run_id = uuid4().hex

        with self.sandbox.create(task) as sandbox:

            # 1. 准备初始代码
            sandbox.prepare_snapshot(
                task.repository.base_commit
            )

            # 2. 创建独立会话
            session = Session(
                session_id=run_id
            )

            # 3. 创建对应版本 Agent
            agent = AgentFactory.create(
                version=agent_version,
                workspace=sandbox.workspace,
                session=session
            )

            # 4. 执行任务
            execution = agent.run(
                prompt=task.prompt,
                max_steps=task.max_steps,
                timeout=task.timeout
            )

            # 5. 提取代码变更
            patch = sandbox.export_patch()

            # 6. 在独立环境中进行验收
            evaluation = self.evaluator.evaluate(
                task=task,
                patch=patch
            )

            # 7. 计算指标
            metrics = self.metrics.calculate(
                execution=execution,
                session=session,
                evaluation=evaluation
            )

            # 8. 持久化评测结果
            self.repository.save(
                run_id=run_id,
                task=task,
                version=agent_version,
                evaluation=evaluation,
                metrics=metrics
            )

            return evaluation
```

生产实现还要保证异常、超时、容器崩溃时也能保存已有轨迹和运行状态。

---

<a id="section-12"></a>

### 十二、第四步：独立验收 Agent 是否真的完成任务

这是整个评测系统最关键的设计。

Agent 最终输出：

```text
登录问题已修复，所有测试已通过。
```

不能直接将这句话作为任务通过依据。

必须检查实际产出。

#### 12.1 独立验收架构

```mermaid
flowchart TB
    subgraph Runtime["Agent 执行环境"]
        A["Agent"] --> B["读取代码"]
        B --> C["修改代码"]
        C --> D["生成 Patch"]
    end

    D --> E["导出代码变更"]

    subgraph Judge["独立验收环境"]
        F["重新加载干净的 Base Commit"]
        G["应用 Agent Patch"]
        H["注入独立隐藏测试"]
        I["运行编译和测试"]
        J["检查业务规则"]

        F --> G --> H --> I --> J
    end

    E --> G

    J --> K{"验收结果"}

    K -->|通过| P["PASS"]
    K -->|失败| Q["FAIL"]

    style Runtime fill:#eff6ff,stroke:#2563eb
    style Judge fill:#f0fdf4,stroke:#16a34a
    style P fill:#dcfce7,stroke:#16a34a
    style Q fill:#fee2e2,stroke:#dc2626
```

Agent 执行环境和验收环境分离，可以减少 Agent 修改测试文件、跳过测试或污染运行环境带来的误判。

#### 12.2 Java 独立验收用例

以订单重复扣款为例。

##### 用例一：重复支付

```java
@Test
void duplicatePaymentShouldOnlyDeductOnce() {

    accountService.create("U001", 1000);

    paymentService.pay("ORDER001", 100);

    paymentService.pay("ORDER001", 100);

    assertEquals(
            900,
            accountService.getBalance("U001")
    );
}
```

##### 用例二：并发重复支付

```java
@Test
void concurrentPaymentShouldBeIdempotent()
        throws Exception {

    accountService.create("U001", 1000);

    int concurrency = 20;

    CountDownLatch start = new CountDownLatch(1);

    try (var executor =
             Executors.newFixedThreadPool(concurrency)) {

        List<Future<?>> futures = new ArrayList<>();

        for (int i = 0; i < concurrency; i++) {

            futures.add(executor.submit(() -> {

                start.await();

                paymentService.pay("ORDER001", 100);

                return null;
            }));
        }

        start.countDown();

        for (Future<?> future : futures) {

            future.get(10, TimeUnit.SECONDS);
        }
    }

    assertEquals(
            900,
            accountService.getBalance("U001")
    );

    assertEquals(
            1,
            paymentRepository.countByOrderId("ORDER001")
    );
}
```

这里只是验收示例，具体还应根据重复支付的业务返回约定处理预期异常。

#### 12.3 验收规则

| 验收项 | 结果 |
|---|---|
| Maven 编译通过 | PASS |
| 原有单元测试通过 | PASS |
| 正常支付测试 | PASS |
| 重复支付测试 | PASS |
| 并发支付测试 | FAIL |
| 余额一致性测试 | FAIL |

最终任务状态：

```text
FAILED
```

即使 Agent 自己声明完成，也不能通过。

##### 验收用例本身也需要验证

一套合格的 Bug 修复验收集至少需要验证：

```text
原始有 Bug 的版本 + 验收测试 = FAIL

人类已修复版本 + 验收测试 = PASS
```

对于原有正常功能，则需要：

```text
修改前 = PASS

修改后 = PASS
```

这两种测试通常称为：

- **Fail-to-Pass**：验证目标问题是否真正修复。
- **Pass-to-Pass**：验证原有功能是否被破坏。

---

<a id="section-13"></a>

### 十三、第五步：数据库如何设计？

建议将执行轨迹和评测结果分开存储，通过 `run_id` 关联。

#### 13.1 数据库 ER 图

```mermaid
erDiagram
    AGENT_VERSION ||--o{ EVAL_RUN : executes
    DATASET ||--o{ EVAL_TASK : contains
    EVAL_TASK ||--o{ EVAL_RUN : evaluated
    EVAL_BATCH ||--o{ EVAL_RUN : schedules

    EVAL_RUN ||--o{ TRACE_EVENT : records
    EVAL_RUN ||--o{ EVAL_CHECK : validates
    EVAL_RUN ||--o{ MODEL_USAGE : consumes
    EVAL_RUN ||--o{ HUMAN_REVIEW : reviews

    AGENT_VERSION {
        string version_id PK
        string git_commit
        string prompt_hash
        json config
    }

    DATASET {
        string dataset_id PK
        string version
    }

    EVAL_TASK {
        string task_id PK
        string dataset_id FK
        string base_commit
        string prompt
        string evaluator_version
    }

    EVAL_BATCH {
        string batch_id PK
        string baseline_id
        datetime created_at
    }

    EVAL_RUN {
        string run_id PK
        string batch_id FK
        string task_id FK
        string version_id FK
        int attempt
        string status
        int duration_ms
    }

    TRACE_EVENT {
        string run_id FK
        int seq
        string event_type
        string turn_id
        int step
        json payload
    }

    EVAL_CHECK {
        string run_id FK
        string check_name
        boolean passed
        string reason
    }

    MODEL_USAGE {
        string run_id FK
        int input_tokens
        int output_tokens
        decimal cost
    }

    HUMAN_REVIEW {
        string run_id FK
        int rework_seconds
        string review_result
    }
```

#### 13.2 执行事件表

```sql
CREATE TABLE trace_event (
    run_id          VARCHAR(64) NOT NULL,
    seq             BIGINT NOT NULL,

    session_id      VARCHAR(64) NOT NULL,
    turn_id         VARCHAR(64),
    step            INT,

    event_type      VARCHAR(64) NOT NULL,

    call_id         VARCHAR(128),
    parent_call_id  VARCHAR(128),

    source_seqs     JSON,

    payload         JSON,

    event_time_ms   BIGINT NOT NULL,

    PRIMARY KEY (run_id, seq)
);
```

建议同时记录以下事件类型。这是扩展设计，不是上游的完整事件枚举。

```text
run/start
run/end

turn/start
turn/end

step/start
step/end

context/build
context/compact/start
context/compact/end

llm/request
llm/response
llm/error
llm/retry

tool/call
tool/result
tool/error

skill/load

evaluation/start
evaluation/result
```

#### 13.3 评测运行表

```sql
CREATE TABLE eval_run (
    run_id           VARCHAR(64) PRIMARY KEY,

    batch_id         VARCHAR(64) NOT NULL,
    task_id          VARCHAR(64) NOT NULL,
    agent_version    VARCHAR(64) NOT NULL,

    attempt          INT NOT NULL,

    execution_status VARCHAR(32) NOT NULL,
    evaluation_status VARCHAR(32) NOT NULL,

    total_steps      INT,
    tool_calls       INT,

    input_tokens     BIGINT,
    output_tokens    BIGINT,

    total_cost       DECIMAL(18, 8),

    duration_ms      BIGINT,

    failure_category VARCHAR(64),
    failure_reason   TEXT,

    started_at       TIMESTAMP,
    finished_at      TIMESTAMP
);
```

这里特意区分两个状态。

```text
execution_status  = COMPLETED
evaluation_status = FAILED
```

代表 Agent 正常运行结束，但是没有完成业务任务。

这个区别非常重要。

---

<a id="section-14"></a>

### 十四、第六步：如何设计 Agent 核心评测指标？

建议将指标分为四个维度。

```mermaid
flowchart TB
    M["Agent Evaluation Metrics"]

    M --> Q["任务质量"]
    M --> E["执行效率"]
    M --> C["运行成本"]
    M --> R["稳定性"]

    Q --> Q1["任务通过率"]
    Q --> Q2["人工返工时间"]
    Q --> Q3["原有功能回归率"]

    E --> E1["任务耗时"]
    E --> E2["执行步骤数"]
    E --> E3["无效工具调用"]

    C --> C1["Token 消耗"]
    C --> C2["单任务成本"]
    C --> C3["成功任务成本"]

    R --> R1["重复执行一致性"]
    R --> R2["超时率"]
    R --> R3["异常率"]

    style Q fill:#dcfce7,stroke:#16a34a
    style E fill:#dbeafe,stroke:#2563eb
    style C fill:#fef3c7,stroke:#d97706
    style R fill:#fce7f3,stroke:#db2777
```

#### 14.1 任务通过率 Task Success Rate

最核心的指标：

```text
任务通过率 = 独立验收通过的运行次数 / 有效评测运行次数
```

例如：

```text
100 个任务

通过：82
失败：18

通过率 = 82%
```

如果有基础设施故障，需要单独统计，并明确有效评测分母，不能直接把正常的 Agent 超时或执行失败排除掉。

---

#### 14.2 Pass@1 和 Pass@K

由于大模型存在随机性，同一个任务建议重复执行。

例如：

| 任务 | 第一次 | 第二次 | 第三次 |
|---|---|---|---|
| T001 | ✅ | ✅ | ✅ |
| T002 | ❌ | ✅ | ✅ |
| T003 | ❌ | ❌ | ✅ |
| T004 | ❌ | ❌ | ❌ |

可以得到：

| 指标 | 结果 |
|---|---:|
| 首次尝试通过率 | 25% |
| 12 次运行的平均通过率 | 50% |
| 3 次内至少成功一次的任务比例 | 75% |
| 3 次全部成功的任务比例 | 25% |

其中，Pass@1 可以通过重复采样的平均通过率估计，Pass@3 在每个任务恰好采样三次时可直接统计至少成功一次的任务比例。

对生产环境而言，建议特别关注：

- 单次执行的成功概率。
- 重复执行的稳定性。
- 完成一次成功任务实际需要付出的成本。

---

#### 14.3 人工返工时间 Human Rework Time

这是你提出的需求中非常有价值的一个指标。

例如 Agent 完成一个功能后，人工还需要：

| 操作 | 耗时 |
|---|---:|
| 补充遗漏逻辑 | 10 分钟 |
| 修复并发问题 | 20 分钟 |
| 修复测试 | 5 分钟 |
| 合计 | 35 分钟 |

可以建立人工审核界面：

```text
任务：JAVA-ORDER-001

Agent Version：v1.2

验收结果：部分通过

人工审核结果：
○ 直接接受
○ 少量修改
● 大量修改
○ 完全重写

人工返工时间：[35] 分钟

失败原因：
[未处理并发重复支付]

[提交审核]
```

需要注意：

```text
PR 创建时间到合并时间 ≠ 人工返工时间
```

PR 可能等待了两天才有人审核。

建议记录实际投入的人工修复时间，并区分审核时间、等待时间和修改时间。没有采集到的返工时间应标记为缺失，不能默认记为零。

---

#### 14.4 单任务成本 Cost Per Task

假设模型计费方式如下，价格仅为演示：

```text
Input  Token：$1 / 百万 Token
Output Token：$4 / 百万 Token
```

计算公式：

```python
from decimal import Decimal


def calculate_cost(
    input_tokens: int,
    output_tokens: int
) -> Decimal:

    input_price = Decimal("1")

    output_price = Decimal("4")

    return (
        input_tokens * input_price
        + output_tokens * output_price
    ) / Decimal("1000000")
```

实际计费还要根据模型提供商区分：

- 缓存命中输入。
- 缓存未命中输入。
- 输出 Token。
- 推理 Token 的计费口径。
- 重试请求。
- 子 Agent。
- 上下文压缩请求。
- Sandbox 和付费工具成本。

需要保存运行时的价格版本，避免后续模型降价导致历史成本无法还原。

#### 14.5 更值得关注的指标：每个成功任务的成本

```text
每个成功任务的成本
= 全部运行成本 / 成功任务数量
```

举例：

| 指标 | Agent V1 | Agent V2 |
|---|---:|---:|
| 任务数量 | 100 | 100 |
| 总成本 | $10 | $15 |
| 单任务平均成本 | $0.10 | $0.15 |
| 成功数量 | 40 | 90 |
| 通过率 | 40% | 90% |
| 每个成功任务成本 | $0.25 | $0.167 |

虽然 V2 单次运行更贵，但完成一个成功任务的平均成本更低。

如果还要评估实际研发收益，可以进一步计算：

```text
任务综合成本
= 模型费用
+ 工具费用
+ Sandbox 成本
+ 人工返工时间 × 人工单位时间成本
```

---

<a id="section-15"></a>

### 十五、第七步：如何实现回归测试？

假设已经发布的版本为：

```text
Baseline：Agent V1.0
```

你准备修改上下文压缩策略：

```text
Candidate：Agent V1.1
```

两者使用相同版本的评估集、模型配置、验收器和执行环境。

```mermaid
flowchart TB
    DS[("Dataset V1<br/>100 个固定任务")]

    DS --> A["Baseline V1.0"]
    DS --> B["Candidate V1.1"]

    A --> AR["Baseline Results"]
    B --> BR["Candidate Results"]

    AR --> C["逐任务对比"]
    BR --> C

    C --> D["新增成功任务"]
    C --> E["新增失败任务"]
    C --> F["成本变化"]
    C --> G["耗时变化"]

    D --> H{"Regression Gate"}
    E --> H
    F --> H
    G --> H

    H -->|PASS| P["允许发布"]
    H -->|FAIL| Q["阻止发布并分析"]

    style H fill:#fef3c7,stroke:#d97706
    style P fill:#dcfce7,stroke:#16a34a
    style Q fill:#fee2e2,stroke:#dc2626
```

#### 15.1 回归对比结果

以下为模拟数据。

| 指标 | Baseline V1.0 | Candidate V1.1 | 变化 |
|---|---:|---:|---:|
| 任务通过率 | 80% | 86% | +6 个百分点 |
| 平均 Token | 25,000 | 18,000 | -28% |
| 平均执行时间 | 60s | 48s | -20% |
| 平均工具调用 | 12 | 9 | -25% |
| 单任务成本 | $0.20 | $0.15 | -25% |
| 平均人工返工 | 20min | 12min | -40% |

看起来 V1.1 全面提升。

但是仍然需要检查具体任务的回归情况。

#### 15.2 逐任务对比

| 任务 | V1.0 | V1.1 | 变化 |
|---|---|---|---|
| T001 | PASS | PASS | 保持通过 |
| T002 | FAIL | PASS | 修复 |
| T003 | PASS | FAIL | 🔴 回归 |
| T004 | FAIL | FAIL | 仍未解决 |

假设 100 个任务的结果是：

```text
两个版本都成功：76

V1 成功、V2 失败：4

V1 失败、V2 成功：10

两个版本都失败：10
```

那么：

```text
V1 通过率 = 80%

V2 通过率 = 86%

新增成功任务 = 10

回归任务 = 4

原通过任务回归率 = 4 / 80 = 5%
```

即使整体成功率提升，也可能破坏了某些原本能够完成的关键任务。

特别是支付、订单、资产等核心业务，应该设置独立的准入规则。

---

<a id="section-16"></a>

### 十六、如何自动判断是否允许发布？

可以使用 YAML 定义回归门槛。

```yaml
regression_gate:

  min_success_rate: 0.80

  max_success_rate_drop: 0.02

  max_cost_increase: 0.10

  max_latency_increase: 0.15

  max_critical_regressions: 0

  max_timeout_rate: 0.03

  min_valid_tasks: 100
```

这些是示例阈值，需要结合业务和历史波动调整。

核心代码：

```python
def check_regression(baseline, candidate, policy):

    errors = []

    if candidate.valid_tasks < policy.min_valid_tasks:
        errors.append("有效评测任务不足")

    if candidate.success_rate < policy.min_success_rate:
        errors.append("任务通过率未达到要求")

    success_drop = (
        baseline.success_rate
        - candidate.success_rate
    )

    if success_drop > policy.max_success_rate_drop:
        errors.append("任务成功率下降")

    if candidate.avg_cost > (
        baseline.avg_cost
        * (1 + policy.max_cost_increase)
    ):
        errors.append("单任务成本增长过高")

    if candidate.p95_duration > (
        baseline.p95_duration
        * (1 + policy.max_latency_increase)
    ):
        errors.append("P95 执行耗时增长过高")

    if (
        candidate.critical_regressions
        > policy.max_critical_regressions
    ):
        errors.append("核心业务任务发生回归")

    if candidate.timeout_rate > policy.max_timeout_rate:
        errors.append("超时率过高")

    return {
        "passed": len(errors) == 0,
        "errors": errors
    }
```

由于 Agent 执行具有随机性，生产系统还应该增加配对重复实验、置信区间和边界结果复测，避免一次偶然失败导致错误判断。

---

<a id="section-17"></a>

### 十七、如何利用链路追踪定位高频失败？

这就是第一部分的 Trace 系统与第二部分评测系统结合的地方。

假设有 1000 次评测，其中 200 次失败。

需要对失败进行分类。

#### 17.1 失败分类体系

| 失败类型 | 说明 | 示例 |
|---|---|---|
| UNDERSTANDING_ERROR | 需求理解错误 | 把修改接口理解成新增接口 |
| CONTEXT_MISSING | 缺失上下文 | 未读取相关 Mapper |
| COMPACTION_LOSS | 压缩丢失关键信息 | 忘记用户要求兼容旧接口 |
| TOOL_SELECTION_ERROR | 工具选择错误 | 明明需要搜索却直接修改 |
| TOOL_EXECUTION_ERROR | 工具执行失败 | Maven 命令失败 |
| CODE_ERROR | 代码逻辑错误 | 并发扣款问题 |
| VERIFICATION_MISSING | 缺少验证 | 修改代码后未执行测试 |
| LOOP_DETECTED | 重复循环 | 重复读取相同文件 |
| BUDGET_EXCEEDED | 超出预算 | 达到最大 Step |
| MODEL_ERROR | 模型服务异常 | API 超时 |
| INFRA_ERROR | 基础设施故障 | Sandbox 启动失败 |
| EVALUATOR_ERROR | 验收器异常 | 隐藏测试环境配置错误 |

#### 17.2 失败分析示例

以下为示例统计。

```text
失败原因分布

上下文缺失       ████████████████████  30%
工具选择错误     ███████████████       22%
代码逻辑错误     ████████████          18%
未运行测试       ████████              12%
重复执行循环     ██████                 9%
模型异常         ███                    5%
其他             ██                     4%
```

假设上下文缺失占 30%，继续查看 Trace：

```text
Task：JAVA-ORDER-001

Step 1
  search_files("PaymentService")

Step 2
  read_file("PaymentService.java")

Step 3
  context/compact
  原始上下文：62,000 tokens
  压缩后：8,000 tokens

Step 4
  edit_file("PaymentService.java")

Step 5
  Final Answer：已完成
```

通过对比压缩前后的内容发现：

```text
压缩前：
支付回调需要保证跨实例并发幂等。

压缩后：
需要修复重复支付。
```

这里可以提出一个待验证的假设：

```text
上下文压缩可能丢失了跨实例并发约束。
```

然后修改摘要策略：

```text
V1：通用摘要。

V2：强制保留用户约束、验收标准、
    未完成任务、关键文件及失败测试。
```

再运行相同任务集验证。

```mermaid
flowchart LR
    A["评测失败"] --> B["查看 Trace"]
    B --> C["失败分类"]
    C --> D["定位可能原因"]
    D --> E["修改 Agent 策略"]
    E --> F["重新运行固定任务集"]
    F --> G{"效果改善？"}
    G -->|是| H["更新基线"]
    G -->|否| B

    style H fill:#dcfce7,stroke:#16a34a
```

这才形成了完整的 Agent 持续优化闭环。

需要注意，Trace 可以帮助定位线索，不能仅凭一次轨迹就确认因果关系，仍然要通过控制变量实验验证。

---

<a id="section-18"></a>

### 十八、Agent 评测平台应该如何展示？

我建议最终建设四个核心页面。

#### 页面一：评测总览 Dashboard

```text
┌────────────────────────────────────────────────────────────────┐
│ Agent Evaluation Dashboard                   Version v1.2.0   │
├────────────────────────────────────────────────────────────────┤
│                                                                │
│  任务通过率       单任务成本        P95 耗时       人工返工      │
│                                                                │
│    86%             $0.15            87s            12 min      │
│   ↑ 6pp           ↓ 25%            ↓ 18%           ↓ 40%       │
│                                                                │
├────────────────────────────────────────────────────────────────┤
│                                                                │
│  版本成功率趋势                                                 │
│                                                                │
│  90%                                      ●                    │
│  80%                           ●─────────╯                     │
│  70%                ●─────────╯                                │
│  60%     ●─────────╯                                           │
│                                                                │
│         v0.9       v1.0        v1.1        v1.2                │
│                                                                │
├────────────────────────────────────────────────────────────────┤
│  高频失败原因                  各任务类型通过率                 │
│                                                                │
│  Context Missing   30%        Bug Fix           92%            │
│  Tool Selection    22%        Feature           85%            │
│  Code Error        18%        Refactor          78%            │
│  Verification      12%        Concurrency       65%            │
└────────────────────────────────────────────────────────────────┘
```

#### 页面二：任务列表

```text
Task ID     Version   Result   Steps   Tokens   Cost    Duration

JAVA-001    v1.2      PASS       8     18000    $0.12     32s
JAVA-002    v1.2      FAIL      15     52000    $0.38     98s
JAVA-003    v1.2      PASS       5      9000    $0.06     18s
JAVA-004    v1.2      TIMEOUT   30     89000    $0.75    600s
```

#### 页面三：执行详情

```text
Task: JAVA-002

[需求描述] [执行轨迹] [代码 Diff] [验收结果] [人工审核]

Step 1  LLM Request              1500 tokens
        └── search_files          SUCCESS

Step 2  LLM Request              3200 tokens
        └── read_file             SUCCESS

Step 3  Context Compaction
        └── 62000 → 8000 tokens

Step 4  LLM Request              8400 tokens
        └── edit_file             SUCCESS

Step 5  Final Answer              COMPLETED

Independent Evaluation
        ├── Compile               PASS
        ├── Existing Tests        PASS
        └── Concurrent Test       FAIL
```

#### 页面四：版本对比

```text
                 Baseline V1          Candidate V2

Task             JAVA-002             JAVA-002

Result           PASS                 FAIL

Steps            12                   7

Tokens           32,000               18,000

Cost             $0.25                $0.14

Context          保留完整约束          部分约束缺失

Tools            读取 6 个文件         读取 3 个文件

Tests            执行完整测试          未执行并发测试
```

这个页面对 Agent 开发人员尤其重要，可以直接对比两个版本的执行路径、模型输入、工具使用及代码差异。

---

<a id="section-19"></a>

### 十九、结合你当前的 agent-harness 项目，应该怎么落地？

我查看了你目前的 [engine.py](../src/agent_harness/engine.py)，你已经有一些可以直接复用的基础：

```python
turn_id = str(uuid4())

history.append(
    Message("user", prompt, turn_id=turn_id)
)

for step in range(max_steps):

    request_history = context_manager.build(history)

    decision = model.decide(request_history)
```

你已经有：

- Session。
- Turn ID。
- Step 循环。
- 模型决策。
- Tool Call ID。
- Context Manager。
- SQLite 会话存储相关实现。

建议下一步逐层增加 Trace 和 Evaluation。

#### 19.1 推荐项目目录

```text
agent-harness/
│
├── src/
│   └── agent_harness/
│       │
│       ├── engine.py
│       │
│       ├── session/
│       ├── context/
│       ├── models/
│       ├── tools/
│       │
│       ├── tracing/                 # 链路追踪
│       │   ├── event.py
│       │   ├── recorder.py
│       │   ├── store.py
│       │   ├── projection.py
│       │   └── metrics.py
│       │
│       └── evaluation/              # 评测系统
│           ├── task.py
│           ├── dataset.py
│           ├── runner.py
│           ├── sandbox.py
│           ├── evaluator.py
│           ├── baseline.py
│           ├── comparator.py
│           └── report.py
│
├── evals/
│   ├── datasets/
│   │   ├── java-bugfix/
│   │   └── python-bugfix/
│   │
│   ├── evaluators/
│   ├── baselines/
│   └── policies/
│
├── tests/
└── docs/
```

#### 19.2 第一个需要实现的核心类 TraceRecorder

```python
from dataclasses import dataclass
from time import time_ns
from uuid import uuid4


@dataclass(frozen=True)
class TraceEvent:

    run_id: str

    seq: int

    event_type: str

    timestamp_ms: int

    turn_id: str

    step: int | None

    payload: dict
```

```python
class TraceRecorder:

    def __init__(self, store, turn_id):

        self.run_id = uuid4().hex

        self.turn_id = turn_id

        self.store = store

        self.seq = 0

    def append(
        self,
        event_type: str,
        step: int | None = None,
        **payload
    ):

        self.seq += 1

        event = TraceEvent(
            run_id=self.run_id,
            seq=self.seq,
            event_type=event_type,
            timestamp_ms=time_ns() // 1_000_000,
            turn_id=self.turn_id,
            step=step,
            payload=payload
        )

        self.store.append(event)

        return event
```

这是单线程教学版本。以后支持并行工具时，事件序号分配和写入需要保证并发安全。

#### 19.3 在你现有 Engine 中增加埋点

原来：

```python
request_history = context_manager.build(history)

decision = model.decide(request_history)
```

增加追踪之后：

```python
trace.append(
    "context/build/start",
    step=step,
    history_count=history.message_count
)

request_history = context_manager.build(history)

trace.append(
    "context/build/end",
    step=step,
    request_count=len(request_history)
)

request_event = trace.append(
    "llm/request",
    step=step,
    message_count=len(request_history)
)

try:

    decision = model.decide(request_history)

    trace.append(
        "llm/response",
        step=step,
        source_seq=request_event.seq,
        decision_type=type(decision).__name__
    )

except Exception as e:

    trace.append(
        "llm/error",
        step=step,
        source_seq=request_event.seq,
        error_type=type(e).__name__
    )

    raise
```

后续再增加：

```python
trace.append("tool/call", ...)
trace.append("tool/result", ...)
trace.append("context/compact", ...)
trace.append("skill/load", ...)
```

建议模型适配层负责采集真实的 API usage，工具执行层负责记录真实输入、输出、耗时和错误。

工具参数、模型上下文可能包含密钥、个人信息和私有代码，需要在持久化前进行脱敏，并限制原始数据访问权限。

---

<a id="section-20"></a>

### 二十、建议你的技术选型

结合你现在的 Python Agent 项目，以及你的 Java 技术背景，我建议按规模选择技术。

| 模块 | 第一阶段个人项目 | 后续企业级平台 |
|---|---|---|
| Agent Engine | Python | Python |
| Trace Store | SQLite | PostgreSQL / ClickHouse |
| 原始日志 | JSONL | S3 / MinIO |
| 任务调度 | Python 并发执行 | Kafka / RabbitMQ + Worker |
| Sandbox | Docker | Kubernetes Job / 隔离执行环境 |
| 评测 API | FastAPI | Spring Boot / FastAPI |
| 前端 | React + ECharts | React + ECharts |
| 自动回归 | GitHub Actions | Jenkins / GitLab CI |
| 链路标准 | 自定义结构化事件 | OpenTelemetry + Agent 业务事件 |
| 报告 | Markdown / HTML | Dashboard |

不建议你一开始就引入 Kafka、ClickHouse、Kubernetes 等基础设施。

先用 Python、SQLite、Docker 和固定任务集，就可以跑通完整的评测闭环。

---

<a id="section-21"></a>

### 二十一、推荐的学习和开发顺序

结合你正在手写 Agent Engine 的进度，我建议按下面五个阶段推进。

| 阶段 | 实现内容 | 验收标准 |
|---|---|---|
| 第一阶段 | TraceRecorder、TraceEvent、SQLite | 能完整记录一次任务的执行过程 |
| 第二阶段 | Trajectory Projection | 能还原每一步模型与工具执行情况 |
| 第三阶段 | Dataset、Sandbox、Evaluator | 能独立验收 10 个真实仓库任务 |
| 第四阶段 | Version、Baseline、Comparator | 能比较两个 Agent 版本 |
| 第五阶段 | Dashboard、CI、失败归因 | 能自动发现回归并定位失败原因 |

最终形成以下完整体系：

```mermaid
flowchart TB
    A["Agent Engine<br/>执行任务"]
    B["Tracing<br/>记录发生了什么"]
    C["Trajectory<br/>还原如何执行"]
    D["Evaluation<br/>判断是否完成"]
    E["Metrics<br/>衡量质量与成本"]
    F["Regression<br/>判断变更是否退化"]
    G["Failure Analysis<br/>定位高频失败"]
    H["Optimization<br/>优化 Prompt / Context / Skills"]

    A --> B --> C --> D --> E --> F --> G --> H
    H --> A

    style A fill:#dbeafe,stroke:#2563eb
    style D fill:#dcfce7,stroke:#16a34a
    style F fill:#fef3c7,stroke:#d97706
    style H fill:#fce7f3,stroke:#db2777
```

---

<a id="section-22"></a>

### 二十二、总结

如果从架构师的角度理解，整个 Agent 工程体系可以归纳成五个核心问题。

| 系统 | 解决的问题 |
|---|---|
| Agent Runtime | Agent 如何执行任务？ |
| Tracing | Agent 执行过程中发生了什么？ |
| Evaluation | Agent 是否真正完成了任务？ |
| Regression | Agent 修改后是否比之前更好？ |
| Optimization | 下一步应该优化哪个环节？ |

其中：

```text
Tracing    = 事件采集 + 持久化 + 执行轨迹重建

Evaluation = 固定任务集 + 隔离执行 + 独立验收

Regression = 版本管理 + 基线对比 + 发布准入

Optimization = 失败分类 + 轨迹分析 + 控制变量实验
```

**我建议你接下来优先实现 TraceRecorder 和 Trajectory Projection。** 这两部分可以直接接入你已有的 Agent Loop，在此基础上再建设评测系统，就能够做到每一个失败任务都有完整的执行证据，每一次 Agent 策略修改都有可量化的验证结果。
