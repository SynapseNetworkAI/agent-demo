import {
  Action,
  AgentRole,
  DeliveryStatus,
  Priority,
  StepKind,
  StepPurpose,
  gitAddress,
  StepStatus,
  TaskKind,
  Verdict,
  WorkflowState,
  taskInput,
  type CardData,
  type DetailData,
  type TaskInput,
  type DecideTask,
  type ReconcileTask,
  type ReverifyTask,
  type RetryTask,
} from './contracts'

export const purposeNames: Record<StepPurpose, string> = {
  [StepPurpose.Develop]: '开发',
  [StepPurpose.WriteTests]: '编写测试',
  [StepPurpose.Repair]: '修复',
}
export const kinds = Object.values(TaskKind)
export const priorities = Object.values(Priority)
export const agents = Object.values(AgentRole)
export const blank: TaskInput = {
  title: '',
  criteria: '',
  kind: TaskKind.Feature,
  priority: Priority.Medium,
  agent: AgentRole.Code,
  repository: '',
  target_branch: 'main',
}

export enum Lane {
  Pending = 'pending',
  Working = 'working',
  Failed = 'failed',
  Review = 'review',
  Done = 'done',
}
export const columns: Record<Lane, string> = {
  [Lane.Pending]: '待执行',
  [Lane.Working]: '执行中',
  [Lane.Failed]: '失败',
  [Lane.Review]: '待验收',
  [Lane.Done]: '已完成',
}
enum Phase {
  Submitted,
  Execute,
  Test,
  Verify,
  Deliver,
  Complete,
}
export const phases = ['提交', '开发', '写测试', '验收', '草稿 PR'] as const
interface Presentation {
  lane: Lane
  label: string
  phase: Phase | null
}

// 同一个后端状态在卡片、列表和详情中只定义一次。阻塞可能发生在不同阶段，不猜测进度。
const states: Record<WorkflowState, Presentation> = {
  [WorkflowState.Pending]: { lane: Lane.Pending, label: '待执行', phase: Phase.Submitted },
  [WorkflowState.Executing]: { lane: Lane.Working, label: '执行中', phase: Phase.Execute },
  [WorkflowState.Verifying]: { lane: Lane.Review, label: '待验收', phase: Phase.Verify },
  [WorkflowState.WaitingApproval]: { lane: Lane.Review, label: '待审批', phase: Phase.Verify },
  [WorkflowState.Delivering]: { lane: Lane.Working, label: '创建草稿', phase: Phase.Deliver },
  [WorkflowState.Unknown]: { lane: Lane.Review, label: '待核对', phase: Phase.Deliver },
  [WorkflowState.Blocked]: { lane: Lane.Failed, label: columns[Lane.Failed], phase: null },
  [WorkflowState.Ready]: { lane: Lane.Done, label: '已完成', phase: Phase.Complete },
  [WorkflowState.Cancelled]: { lane: Lane.Done, label: '已拒绝', phase: Phase.Verify },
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
  get state(): Presentation {
    // 活动阶段可能保留原状态，但末步已经失败。核对中的远端操作和终态仍以工单为准。
    const { status, step_status } = this.data
    if (
      step_status === StepStatus.Failed &&
      (status === WorkflowState.Executing ||
        status === WorkflowState.Verifying ||
        status === WorkflowState.Delivering)
    )
      return states[WorkflowState.Blocked]
    // 自动和手动重试共用 PENDING。旧错误仍可能保留，不能按 error 是否为空来分列。
    if (status === WorkflowState.Executing && step_status === StepStatus.Pending)
      return { lane: Lane.Pending, label: '等待领取', phase: Phase.Submitted }
    if (status === WorkflowState.Executing && this.data.step_purpose) {
      const purpose = this.data.step_purpose
      return { lane: Lane.Working, label: purposeNames[purpose] + '中',
        phase: purpose === StepPurpose.WriteTests ? Phase.Test : Phase.Execute }
    }
    return states[status]
  }
  get inReviewCenter() {
    return this.state.lane === Lane.Review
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

export type Command = DecideTask | ReconcileTask | ReverifyTask | RetryTask

// 审批也绑定候选 SHA，必须先判断 decision。弹窗和 HTTP 路由共用此处的动作。
export function commandAction(command: Command): Action {
  if ('decision' in command) return command.decision
  if ('candidate_sha' in command) return Action.Reverify
  if ('operation_id' in command) return Action.Reconcile
  return Action.Retry
}

export class TaskDetail extends Task<DetailData> {
  // 以此新建只复用表单内容，绝不复制旧任务的会话、状态、审批证据和请求编号。
  copyInput(): TaskInput {
    const { title, criteria, kind, priority, agent, repository, target_branch } = this.data
    // 历史任务可能只有项目别名。复制其余字段，保留重新填写完整地址的机会。
    return { title, criteria, kind, priority, agent,
      repository: gitAddress.safeParse(repository).success ? repository : '', target_branch }
  }

  allows(action: Action) {
    const t = this.data
    if (!t.allowed_actions.includes(action)) return false
    if (action === Action.Reverify) {
      // 只接受服务端认定的环境故障。详情轮询期间也不能把旧报告用于另一个提交。
      return t.status === WorkflowState.Blocked && t.step_status === StepStatus.Failed &&
        t.report !== null && t.report.verdict !== Verdict.Pass &&
        t.report.candidate_sha === t.candidate_sha && !t.decision && !t.delivery
    }
    if (action === Action.Retry) {
      // 失败列涵盖多个阶段。当前重试接口只能重排执行步骤，不能重发交付请求。
      const step = t.steps.at(-1)
      return (
        (t.status === WorkflowState.Blocked || t.status === WorkflowState.Executing) &&
        step?.kind === StepKind.Execute &&
        step.status === StepStatus.Failed &&
        step.step_id === t.step &&
        t.step_status === StepStatus.Failed
      )
    }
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
    if (action === Action.Retry) return base
    if (action === Action.Reconcile) {
      return { ...base, operation_id: this.data.delivery!.operation_id }
    }
    const candidate = {
      ...base,
      report_id: this.data.report!.report_id,
      candidate_sha: this.data.report!.candidate_sha,
    }
    return action === Action.Reverify ? candidate : { ...candidate, decision: action }
  }
}
