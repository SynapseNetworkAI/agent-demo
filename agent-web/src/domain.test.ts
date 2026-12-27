import { expect, it } from 'vitest'
import {
  Action,
  AgentRole,
  Priority,
  TaskKind,
  StepKind,
  StepStatus,
  WorkflowState,
  receipt,
  taskInput,
  detail,
  Verdict,
} from './contracts'
import { blank, columns, commandAction, Lane, Task, TaskDetail } from './domain'

// 仅验证对象不变量和输入约束，不替换 API 客户端，也不拦截网络。
const input = { ...blank, repository: 'https://github.com/example/board.git', title: '检查分页', criteria: '按更新时间排列' }
const card = { run_id: 1, version: 1, updated_at: 100, ...input }

it('每个后端状态都有对应列，未确认记录保留在验收中心', () => {
  for (const status of Object.values(WorkflowState)) {
    const task = new Task({ ...card, status })
    expect(columns[task.state.lane]).toBeTruthy()
    if (status === WorkflowState.Unknown) expect(task.state.lane).toBe(Lane.Review)
  }
})
it('同一执行阶段根据步骤快照分列，旧的错误文案不会让重试中的任务留在失败列', () => {
  const task = (step_status: StepStatus) =>
    new Task({ ...card, status: WorkflowState.Executing, step_status, error: '上次失败' })
  expect(task(StepStatus.Failed).state.lane).toBe(Lane.Failed)
  expect(task(StepStatus.Failed).state.label).toBe('失败')
  expect(task(StepStatus.Failed).inReviewCenter).toBe(false)
  expect(task(StepStatus.Pending).state.lane).toBe(Lane.Pending)
  expect(task(StepStatus.Running).state.lane).toBe(Lane.Working)
  expect(new Task({ ...card, status: WorkflowState.Blocked }).state.lane).toBe(Lane.Failed)
})
it.each([WorkflowState.Executing, WorkflowState.Verifying, WorkflowState.Delivering])(
  '%s 阶段的末步失败时，统一进入失败列',
  (status) => {
    const task = new Task({ ...card, status, step_status: StepStatus.Failed })
    expect(task.state).toMatchObject({ lane: Lane.Failed, label: '失败' })
    expect(task.inReviewCenter).toBe(false)
  },
)
it('验收完成但修复次数耗尽时，即使验收步骤成功运行，任务仍失败', () => {
  const blocked = new Task({ ...card, status: WorkflowState.Blocked, step_status: StepStatus.Succeeded })
  expect(blocked.state.lane).toBe(Lane.Failed)
  expect(blocked.state.label).toBe('失败')
})
it('等待核对、已交付和已拒绝有独立含义，不能仅凭上一步的失败判定任务失败', () => {
  const task = (status: WorkflowState) => new Task({ ...card, status, step_status: StepStatus.Failed })
  expect(task(WorkflowState.Unknown).state.label).toBe('待核对')
  expect(task(WorkflowState.Ready).state.lane).toBe(Lane.Done)
  expect(task(WorkflowState.Cancelled).state.label).toBe('已拒绝')
})
it('验收和人工审批共用一列，保留可搜索的审批标记', () => {
  const verify = new Task({ ...card, status: WorkflowState.Verifying })
  const approve = new Task({ ...card, status: WorkflowState.WaitingApproval })
  expect(Object.values(columns)).toEqual(['待执行', '执行中', '失败', '待验收', '已完成'])
  expect(verify.state.lane).toBe(Lane.Review)
  expect(approve.state.lane).toBe(Lane.Review)
  expect(approve.matches('待审批')).toBe(true)
  expect(verify.inReviewCenter && approve.inReviewCenter).toBe(true)
  expect(new Task({ ...card, status: WorkflowState.Unknown }).inReviewCenter).toBe(true)
})
it('编号和搜索复用任务对象', () => {
  const task = new Task({ ...card, status: WorkflowState.Pending })
  expect(task.code).toBe('AG-1')
  expect(task.matches('ag-1')).toBe(true)
  expect(task.matches('检查')).toBe(true)
  expect(task.matches('已完成')).toBe(false)
})
it('输入只接受表单字段，拒绝旧演示字段、自选状态和会话', () => {
  expect(
    taskInput.parse({
      ...input,
      kind: TaskKind.Test,
      priority: Priority.High,
      agent: AgentRole.Test,
    }),
  ).toMatchObject({ title: input.title })
  for (const change of [
    { title: ' ' },
    { scenario: 'plan' },
    { status: WorkflowState.Ready },
    { session_id: 'other' },
  ])
    expect(taskInput.safeParse({ ...input, ...change }).success).toBe(false)
})
it('拒绝无法识别的状态和缺少任务号的回执', () => {
  expect(
    receipt.safeParse({ status: 'FINISHED', version: 1, session_id: 's', run_id: 1 }).success,
  ).toBe(false)
  expect(
    receipt.safeParse({ status: WorkflowState.Pending, version: 1, session_id: 's' }).success,
  ).toBe(false)
})
it('只有服务端授权且当前候选与通过报告匹配，才能构造审批命令', () => {
  const sha = 'a'.repeat(40)
  const row = detail.parse({
    ...card,
    status: WorkflowState.WaitingApproval,
    session_id: 's1',
    retries_left: 1,
    steps: [],
    base_sha: null,
    candidate_sha: sha,
    source_branch: null,
    diff: null,
    report: {
      candidate_sha: sha,
      report_id: 'r1',
      created_at: 123000,
      verdict: Verdict.Pass,
      checks: [{ label: '边界', passed: true }],
    },
    decision: null,
    delivery: null,
    allowed_actions: [Action.Approve],
    last_seq: 1,
  })
  const task = new TaskDetail(row)
  expect(task.command(Action.Approve)).toMatchObject({
    expected_version: 1,
    candidate_sha: sha,
    report_id: 'r1',
  })
  expect(task.copyInput()).toEqual(input)
  for (const update of [
    { allowed_actions: [] },
    { candidate_sha: 'b'.repeat(40) },
    { report: null },
  ])
    expect(new TaskDetail({ ...row, ...update }).allows(Action.Approve)).toBe(false)
})

it('原候选重验冻结当前报告和版本，不能退回到执行重试或借用其他提交的报告', () => {
  const sha = 'c'.repeat(40)
  const row = detail.parse({
    ...card, status: WorkflowState.Blocked, session_id: 's1', retries_left: 0,
    step: 'verify-1', step_status: StepStatus.Failed,
    steps: [{ step_id: 'verify-1', status: StepStatus.Failed, kind: StepKind.Verify,
              error: '缺少模块', turn_id: null }],
    base_sha: 'a'.repeat(40), candidate_sha: sha, source_branch: null, diff: null,
    report: { candidate_sha: sha, report_id: 'r2', verdict: Verdict.Inconclusive,
              created_at: 123000, checks: [{ label: '缺少模块', passed: false }] },
    decision: null, delivery: null, allowed_actions: [Action.Reverify], last_seq: 4,
  })
  const command = new TaskDetail(row).command(Action.Reverify)
  expect(commandAction(command)).toBe(Action.Reverify)
  expect(command).toEqual({ expected_version: 1, request_id: expect.any(String),
                            candidate_sha: sha, report_id: 'r2' })
  for (const change of [
    { allowed_actions: [] }, { candidate_sha: 'd'.repeat(40) }, { report: null },
    { status: WorkflowState.Verifying }, { report: { ...row.report!, verdict: Verdict.Pass } },
  ]) expect(new TaskDetail({ ...row, ...change }).allows(Action.Reverify)).toBe(false)
})

it('重试只接受后端授权的失败执行步骤，不复制会话或模型参数', () => {
  const row = detail.parse({
    ...card, status: WorkflowState.Blocked, session_id: 's1', retries_left: 1,
    step: 'execute-1', step_status: StepStatus.Failed,
    steps: [{ step_id: 'execute-1', status: StepStatus.Failed, kind: StepKind.Execute,
              error: '模型 ID 不受支持', turn_id: null }],
    base_sha: null, candidate_sha: null, source_branch: null, diff: null, report: null, decision: null,
    delivery: null, allowed_actions: [Action.Retry], last_seq: 3,
  })
  const task = new TaskDetail(row)
  expect(task.command(Action.Retry)).toEqual({ expected_version: 1, request_id: expect.any(String) })
  expect(task.state.label).toBe('失败')
  expect(new TaskDetail({ ...row, status: WorkflowState.Executing }).allows(Action.Retry)).toBe(true)
  for (const change of [
    { allowed_actions: [] },
    { steps: [] },
    { status: WorkflowState.Ready },
    { status: WorkflowState.Verifying },
    { status: WorkflowState.Delivering },
    { steps: [{ ...row.steps[0], kind: StepKind.Verify }] },
    { steps: [{ ...row.steps[0], kind: StepKind.Reconcile }] },
    { steps: [{ ...row.steps[0], kind: StepKind.Deliver }] },
    { steps: [{ ...row.steps[0], status: StepStatus.Running }] },
  ]) {
    expect(() => new TaskDetail({ ...row, ...change }).command(Action.Retry)).toThrow()
  }
  const queued = new Task({ ...row, status: WorkflowState.Executing, step_status: StepStatus.Pending })
  expect(queued.state.label).toBe('等待领取')
  expect(queued.state.lane).toBe(Lane.Pending)
})
