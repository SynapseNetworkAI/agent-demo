import { expect, it } from 'vitest'
import {
  Action,
  AgentRole,
  Priority,
  TaskKind,
  WorkflowState,
  receipt,
  taskInput,
  detail,
  Verdict,
} from './contracts'
import { blank, columns, Lane, Task, TaskDetail } from './domain'

// 仅验证对象不变量和输入约束，不替换 API 客户端，也不拦截网络。
const input = { ...blank, title: '检查分页', criteria: '按更新时间排列' }
const card = { run_id: 1, version: 1, updated_at: 100, ...input }

it('每个后端状态都有对应列，未确认记录保留在验收中心', () => {
  for (const status of Object.values(WorkflowState)) {
    const task = new Task({ ...card, status })
    expect(columns[task.state.lane]).toBeTruthy()
    if (status === WorkflowState.Unknown) expect(task.state.lane).toBe(Lane.Review)
  }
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
    candidate_sha: sha,
    source_branch: null,
    diff: null,
    report: {
      candidate_sha: sha,
      report_id: 'r1',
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
