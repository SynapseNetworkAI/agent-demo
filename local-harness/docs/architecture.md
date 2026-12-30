# 核心引擎架构设计

本文定义目标行为。新增模块的目录、接口和学习顺序见[项目演进路线](deepseek-harness-context.md#roadmap)。第一版的边界是单进程、可信本地工具、一次请求一份历史。跨会话记忆、并行调用和流式输出留到基础循环稳定后。

## 模块与依赖方向

```mermaid
flowchart LR
    U[调用方] --> SDK[HarnessSession.run]
    SDK --> E[engine.run]
    E --> H[本次消息历史]
    H -->|只读快照| M[Model.decide]
    M -->|Answer| F[EngineResult 含真实轮次号]
    F --> V2[校验完整轮次并保存]
    V2 --> R2[返回 RunResult]
    M -->|Call| V[检查调用与参数]
    V --> R[按名称查找工具]
    R --> T[Tool]
    T -->|结果或可恢复错误| H
    E -->|步数耗尽或致命错误| X[抛出异常]
```

| 模块 | 职责 | 不应承担的工作 |
| --- | --- | --- |
| contracts.py | 定义 Message、Call、Answer、Model、Tool | 网络请求、状态管理 |
| engine.py | 控制轮次、维护调用记录和消息顺序、决定终止 | 解析供应商专用响应 |
| demo.py / 未来的 providers/ | 把消息转换为模型请求，把响应归一为两种决策之一 | 直接执行模型提出的动作 |
| 调用方传入的 tools 映射 | 明确本次允许使用的名称和实现 | 动态导入模型指定的代码 |
| context/、未来的 events.py | 分别负责上下文裁剪和运行观测 | 改变工具执行结果 |

调用方创建模型和工具表，再注入 run。真实模型适配器初始化时接收工具描述和参数 schema，名称应与本次工具表一致。引擎只依赖协议，测试可直接替换模型。

## 一次运行的状态

局部变量包括有序的 history、已经使用的 call_id 集合、当前轮次和 max_steps。每次调用 run 重新创建它们。history 内部可追加，传给模型时转成 tuple。Message 是冻结的数据类。引擎交回 `EngineResult`。SDK 在保存前核对 `validate_turn(result.turn_id, session.snapshot(start))`，不再从历史中猜测轮次号。CLI 保留纯文本输出。

| 状态 | 动作 | 下一步 |
| --- | --- | --- |
| 初始化 | 拒绝空白 prompt 和非正整数预算，写入 user 消息 | 决策 |
| 决策 | 检查预算，消耗一步，调用 decide | Answer 则完成，Call 则检查调用 |
| 检查调用 | 检查 ID 非空且未重复，记录 ID 和 assistant 调用消息 | 查找工具并校验参数 |
| 执行 | 将 JSON 对象解包给工具，要求返回字符串 | 写回 |
| 写回 | 追加与调用 ID 对应的 tool 消息 | 决策 |
| 完成 | 记录 assistant 最终文本并返回 | 停止 |

一次模型决策计一步，工具执行不额外计步。最后一步若仍要求调用工具，直接抛出 StepLimitExceeded，避免执行无法读取结果的动作。默认 8 步最多执行 7 次工具。步数无法中断阻塞的网络请求，适配器须另设超时。

## 逐条跟踪 2 + 3

| 顺序 | role | text | call_id | tool_name |
| --- | --- | --- | --- | --- |
| 1 | user | 2 + 3 等于多少？ | — | — |
| 2 | assistant | `{"a":2,"b":3}` | c1 | add |
| 3 | tool | 5 | c1 | add |
| 4 | assistant | 结果是 5 | — | — |

第一次 decide 只看到第 1 条，第二次看到前 3 条。第 2 条保存原始参数字符串。第 3 条使用相同 ID，使模型适配器可以还原请求与结果的关联。裁剪历史时必须成对保留或删除第 2、3 条。

## 失败处理与权限

- 参数错误、未知工具或工具明确拒绝输入时，写回简短的 tool 错误码，如 INVALID_ARGUMENTS 或 UNKNOWN_TOOL，让模型在剩余预算内修正。仍要保留对应的 assistant 消息。
- 重复 ID、非法决策类型、非字符串工具输出视为协议错误，终止运行。模型连接失败或工具发生未预期异常时向上抛出，避免自动重放有副作用的调用。
- 只允许注册过的工具。解析 JSON 后检查对象类型，再由每个工具验证字段、类型和范围。示例 add 仅演示整数检查。不要用 eval，也不要把工具返回的内容当作系统指令。
- 第一版仅接入无副作用的计算工具。未来写文件、支付等操作要在执行前检查权限和用户授权，并使用持久化幂等键。单次运行的调用 ID 集合无法防止跨请求重复操作。
- 后续按 run_id 记录轮次、工具名、耗时、错误码和停止原因。默认省略原始消息、参数、密钥及工具输出。

## 手写顺序和验收

1. 实现初始化与 Answer 分支。用固定答案的假模型验证只调用一次，空输入不调用模型。
2. 实现 Call 分支和结果写回。启用 test_run，再用记录历史的假模型核对上表前三条的顺序与字段。
3. 增加预算和异常类型。测试 max_steps=1 时直接回答成功、请求工具时工具执行次数为零。
4. 测试非法 JSON、数组参数、未知名称、重复 ID 和工具异常。断言错误可恢复时会写回消息，重复调用不会再次执行。
5. 接入真实模型。用脱敏的响应样本测试适配器，明确拒绝一轮多调用。离线测试继续独立运行。


## SDK 与工作流边界

[AgentHarness](../src/agent_harness/harness/sdk.py) 生成会话号，`start_session()` 不接受外部指定的编号。`resume_session(id)` 返回恢复句柄。执行时若历史缺失，必须停止。一个句柄对应一场对话，一次 `run` 对应一次用户提问，其中可触发多次模型决策和工具调用。

```mermaid
sequenceDiagram
    participant U as 调用方
    participant S as HarnessSession
    participant E as Engine
    participant D as SessionManager
    U->>S: run(prompt)
    S->>D: 打开 SDK 自己的会话
    S->>E: run，传入会话与模型
    E->>E: 生成 turn_id，执行模型和工具循环
    E-->>S: EngineResult
    S->>S: validate_turn 核对本轮完整性
    S->>D: 正常退出后自动保存
    S-->>U: RunResult
```

当模型决策用完或超过时间预算，内部异常会跳过会话保存，SDK 再将它转换为带结束原因的结果。工具可能已经产生外部副作用，不能自动重放。其他执行错误统一抛出 `HarnessError` 并保留异常链。独立使用示例见 [README](../README.md)。调用方的绑定事务见[工作流设计](../../agent-workflow/docs/workflow-harness.md)。
