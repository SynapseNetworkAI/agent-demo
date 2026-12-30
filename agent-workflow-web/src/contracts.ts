import { z } from 'zod'

// 对应 Python 的 workflow/domain/entities.py、workflow/domain/state.py。表单与筛选器共享枚举。
export enum WorkflowState {
  Pending = 'PENDING',
  Executing = 'EXECUTING',
  Verifying = 'VERIFYING',
  WaitingApproval = 'WAITING_APPROVAL',
  Delivering = 'DELIVERING',
  Unknown = 'UNKNOWN',
  Blocked = 'BLOCKED',
  Ready = 'READY',
  Cancelled = 'CANCELLED',
}
export enum TaskKind {
  Feature = '新功能',
  Fix = '缺陷修复',
  Optimization = '优化',
  Docs = '文档',
  Test = '测试',
}
export enum Priority {
  High = '高',
  Medium = '中',
  Low = '低',
}
export enum AgentRole {
  Code = 'Code Agent',
  Core = 'Core Agent',
  Test = 'Test Agent',
  Docs = 'Docs Agent',
  Ops = 'Ops Agent',
}
export enum Action {
  Retry = 'RETRY',
  Reverify = 'REVERIFY',
  Approve = 'APPROVE',
  Reject = 'REJECT',
  Reconcile = 'RECONCILE',
}
export enum Verdict {
  Pass = 'PASS',
  Fail = 'FAIL',
  Inconclusive = 'INCONCLUSIVE',
}
export enum StepKind {
  Execute = 'EXECUTE',
  Verify = 'VERIFY',
  Deliver = 'DELIVER',
  Reconcile = 'RECONCILE',
}
export enum StepPurpose {
  Develop = 'DEVELOP',
  WriteTests = 'WRITE_TESTS',
  Repair = 'REPAIR',
}
export enum StepStatus {
  Pending = 'PENDING',
  Running = 'RUNNING',
  Succeeded = 'SUCCEEDED',
  Failed = 'FAILED',
}
export enum DeliveryStatus {
  Pending = 'PENDING',
  Sending = 'SENDING',
  Unknown = 'UNKNOWN',
  Confirmed = 'CONFIRMED',
  Conflict = 'CONFLICT',
}
export enum MessageRole {
  User = 'user',
  Assistant = 'assistant',
  Tool = 'tool',
}
// 这是已登记尝试的计量完整度，与 WorkflowState 以及任务是否成功无关。
export enum Coverage {
  Complete = 'COMPLETE',
  Partial = 'PARTIAL',
  Unknown = 'UNKNOWN',
}

// 采集看执行尝试，计价看已经落库的用量行。两种进度都由服务端判断。
export enum UsageStatus {
  Complete = 'COMPLETE',
  Partial = 'PARTIAL',
  Unknown = 'UNKNOWN',
}
export enum PricingStatus {
  Priced = 'PRICED',
  Partial = 'PARTIAL',
  Unpriced = 'UNPRICED',
  Unknown = 'UNKNOWN',
}

// 与 FastAPI 的 schemas.py 一一对应。先校验服务端的字段，再把有类型的对象交给领域层。
const id = z.string().regex(/^[A-Za-z0-9_-]{1,128}$/)
const positiveInt = z.int().positive()
const sha = z.string().regex(/^([a-f0-9]{40}|[a-f0-9]{64})$/)
const shared = {
  title: z.string().trim().min(1).max(100),
  kind: z.enum(TaskKind),
  priority: z.enum(Priority),
  agent: z.enum(AgentRole),
}
// API 只接受完整 GitHub 地址，不接收本机目录、访问令牌或 Git 参数。
export const gitAddress = z.string().trim().max(240).regex(
  /^(?:https:\/\/github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)[a-z\d][a-z\d-]{0,38}\/[\w.-]+$/i,
).refine((value) => !value.includes('..') && !value.endsWith('.'))
const target = {
  repository: z.string().min(1),
  target_branch: z.string().trim().min(1).max(200),
  criteria: z.string().trim().min(1).max(800),
}
export const taskInput = z.strictObject({
  ...shared, ...target, repository: gitAddress,
  target_branch: target.target_branch.regex(/^[\p{L}\p{N}_][\p{L}\p{N}_./-]*$/u).refine(
    (ref) => ref !== 'HEAD' && !ref.startsWith('refs/') && !ref.includes('..') &&
      ref.split('/').every((part) => part && !part.startsWith('.') && !part.endsWith('.') && !part.endsWith('.lock')),
  ),
})
export type TaskInput = z.infer<typeof taskInput>
export type CreateTask = TaskInput & { request_id: string }
interface VersionedCommand {
  request_id: string
  expected_version: number
}
// 后端通过任务编号和版本定位失败尝试。前端不能指定 step、模型或强制解除暂停。
export type RetryTask = VersionedCommand
// 审批和重新验收都必须指明用户在详情里看到的同一份候选证据。
interface CandidateCommand extends VersionedCommand {
  candidate_sha: string
  report_id: string
}
export type ReverifyTask = CandidateCommand
export interface DecideTask extends CandidateCommand {
  decision: Action.Approve | Action.Reject
}
export interface ReconcileTask extends VersionedCommand {
  operation_id: string
}

const snapshot = { run_id: positiveInt, version: positiveInt, status: z.enum(WorkflowState) }
export const receipt = z.object({ ...snapshot, session_id: z.string().min(1) })
export type TaskReceipt = z.infer<typeof receipt>
export const card = z.object({
  ...snapshot,
  ...shared,
  updated_at: z.int().nonnegative(),
  step: z.string().nullish(),
  step_status: z.enum(StepStatus).nullish(),
  step_purpose: z.enum(StepPurpose).nullish(),
  error: z.string().nullish(),
})
export type CardData = z.infer<typeof card>
export const page = z.object({
  items: z.array(card),
  next_offset: z.int().nonnegative().nullable(),
})

const step = z.object({
  step_id: z.string(),
  kind: z.enum(StepKind),
  purpose: z.enum(StepPurpose).nullish(),
  status: z.enum(StepStatus),
  turn_id: id.nullable(),
  error: z.string().nullable(),
})
const report = z.object({
  report_id: id,
  created_at: z.int(),
  diagnosis: z.string().nullish(),
  candidate_sha: sha,
  verdict: z.enum(Verdict),
  checks: z.array(z.object({ label: z.string(), passed: z.boolean() })),
})
export type VerificationReport = z.infer<typeof report>
const delivery = z.object({
  operation_id: id,
  status: z.enum(DeliveryStatus),
  pr_number: positiveInt.nullable(),
  pr_url: z.string().nullable(),
  remote_sha: sha.nullable(),
})
export const detail = card.extend({
  ...target,
  session_id: z.string().min(1),
  retries_left: z.int().nonnegative(),
  steps: z.array(step),
  base_sha: sha.nullable(),
  candidate_sha: sha.nullable(),
  source_branch: z.string().nullable(),
  diff: z.string().nullable(),
  report: report.nullable(),
  previous_reports: z.array(report).default([]),
  decision: z.enum([Action.Approve, Action.Reject]).nullable(),
  delivery: delivery.nullable(),
  allowed_actions: z.array(z.enum(Action)),
  last_seq: z.int().nonnegative(),
})
export type DetailData = z.infer<typeof detail>

const count = z.int().nonnegative()
export const costSummary = z.object({
  coverage: z.enum(Coverage),
  usage_status: z.enum(UsageStatus),
  pricing_status: z.enum(PricingStatus),
  collected_attempts: count,
  priced_records: count,
  missing_breakdown_records: count,
  attempt_count: count,
  complete_attempts: count,
  record_count: count,
  call_records: count,
  unpriced_records: count,
  known_tokens: count,
  known_costs: z.array(z.object({
    currency: z.string().regex(/^[A-Z]{3}$/),
    // 服务端已按币种求和。保留纳单位字符串，不能先转成浮点数。
    cost_amount: z.string().regex(/^(0|[1-9]\d*)$/),
  })),
}).refine((s) => s.complete_attempts <= s.collected_attempts &&
  s.collected_attempts <= s.attempt_count && s.call_records <= s.record_count &&
  s.priced_records + s.unpriced_records === s.record_count &&
  s.missing_breakdown_records <= s.unpriced_records && s.known_costs.length <= s.priced_records)
export type CostSummary = z.infer<typeof costSummary>

export const taskCost = z.object({
  run_id: positiveInt,
  summary: costSummary,
  steps: z.array(z.object({
    step_id: z.string().min(1),
    purpose: z.enum(StepPurpose).nullable(),
    summary: costSummary,
  })),
})
export type TaskCost = z.infer<typeof taskCost>

export const events = z.array(
  z.object({
    event_id: z.string(),
    seq: positiveInt,
    event_type: z.string(),
    run_version: positiveInt,
    detail: z.string(),
    created_at: z.int(),
  }),
)
export type TaskEvent = z.infer<typeof events>[number]
export const messages = z.array(
  z.object({
    position: z.int().nonnegative(),
    role: z.enum(MessageRole),
    text: z.string(),
    call_id: z.string().nullable(),
    tool_name: z.string().nullable(),
  }),
)
export type TurnMessage = z.infer<typeof messages>[number]
