import {
  Action,
  AgentRole,
  DeliveryStatus,
  Priority,
  TaskKind,
  Verdict,
  WorkflowState,
  taskInput,
  type CardData,
  type DetailData,
  type TaskInput,
  type DecideTask,
  type ReconcileTask,
} from './contracts'

export const repository = 'agent-demo'
export const kinds = Object.values(TaskKind)
export const priorities = Object.values(Priority)
export const agents = Object.values(AgentRole)
export const blank: TaskInput = {
  title: '',
  criteria: '',
  kind: TaskKind.Feature,
  priority: Priority.Medium,
  agent: AgentRole.Code,
  repository,
  target_branch: 'main',
}

export enum Lane {
  Pending,
  Working,
  Review,
  Done,
}
export const columns = ['待执行', '执行中', '待验收', '已完成'] as const
enum Phase {
  Submitted,
  Execute,
  Verify,
  Review,
  Deliver,
  Complete,
}
export const phases = ['提交', '执行', '验证', '验收', '草稿 PR'] as const
interface Presentation {
  lane: Lane
  label: string
  phase: Phase | null
}

// 同一个后端状态在卡片、列表和详情中只定义一次。阻塞可能发生在不同阶段，不猜测进度。
const states: Record<WorkflowState, Presentation> = {
  [WorkflowState.Pending]: { lane: Lane.Pending, label: '待执行', phase: Phase.Submitted },
  [WorkflowState.Executing]: { lane: Lane.Working, label: '执行中', phase: Phase.Execute },
  [WorkflowState.Verifying]: { lane: Lane.Working, label: '自动验证', phase: Phase.Verify },
  [WorkflowState.WaitingApproval]: { lane: Lane.Review, label: '待验收', phase: Phase.Review },
  [WorkflowState.Delivering]: { lane: Lane.Working, label: '创建草稿', phase: Phase.Deliver },
  [WorkflowState.Unknown]: { lane: Lane.Review, label: '待核对', phase: Phase.Deliver },
  [WorkflowState.Blocked]: { lane: Lane.Review, label: '已阻塞', phase: null },
  [WorkflowState.Ready]: { lane: Lane.Done, label: '已完成', phase: Phase.Complete },
  [WorkflowState.Cancelled]: { lane: Lane.Done, label: '已拒绝', phase: Phase.Review },
}

export class Task<T extends CardData = CardData> {
  constructor(readonly data: Readonly<T>) {}
  get id() {
    return this.data.run_id
  }
  static codeOf(id: number) {
    return `AG-${id}`
  }
  get code() {
    return Task.codeOf(this.id)
  }
  get state() {
    return states[this.data.status]
  }
  get cancelled() {
    return this.data.status === WorkflowState.Cancelled
  }
  get delivered() {
    return this.data.status === WorkflowState.Ready
  }
  get tone() {
    return this.cancelled ? Lane.Pending : this.state.lane
  }
  matches(search: string) {
    return [this.code, this.data.title, this.data.agent, this.state.label].some((value) =>
      value.toLowerCase().includes(search.trim().toLowerCase()),
    )
  }
  updatedAgo(now: number) {
    const minutes = Math.floor((now - this.data.updated_at) / 60000)
    if (minutes < 1) return '刚刚'
    if (minutes < 60) return minutes + ' 分钟前'
    if (minutes < 1440) return Math.floor(minutes / 60) + ' 小时前'
    return Math.floor(minutes / 1440) + ' 天前'
  }
}

export type Command = DecideTask | ReconcileTask

export class TaskDetail extends Task<DetailData> {
  // 以此新建只复用表单内容，绝不复制旧任务的会话、状态、审批证据和请求编号。
  copyInput(): TaskInput {
    const { title, criteria, kind, priority, agent, repository, target_branch } = this.data
    return taskInput.parse({ title, criteria, kind, priority, agent, repository, target_branch })
  }

  allows(action: Action) {
    const t = this.data
    if (!t.allowed_actions.includes(action)) return false
    if (action === Action.Reconcile) {
      return t.status === WorkflowState.Unknown && t.delivery?.status === DeliveryStatus.Unknown
    }
    return (
      t.status === WorkflowState.WaitingApproval &&
      !t.decision &&
      t.report?.verdict === Verdict.Pass &&
      t.candidate_sha === t.report.candidate_sha &&
      t.report.checks.length > 0 &&
      t.report.checks.every((check) => check.passed)
    )
  }

  // 用户点击确认前冻结命令。网络重试沿用同一请求编号，不能自动换成新版本批准。
  command(action: Action): Command {
    if (!this.allows(action)) throw new Error('当前任务不允许此操作')
    const base = { request_id: crypto.randomUUID(), expected_version: this.data.version }
    if (action === Action.Reconcile) {
      return { ...base, operation_id: this.data.delivery!.operation_id }
    }
    return {
      ...base,
      decision: action,
      report_id: this.data.report!.report_id,
      candidate_sha: this.data.report!.candidate_sha,
    }
  }
}
