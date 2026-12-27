import { z } from 'zod'
import {
  Action,
  detail,
  gitAddress,
  events,
  messages,
  page,
  receipt,
  taskCost,
  taskInput,
  type CreateTask,
  type TaskCost,
  type TaskEvent,
  type TaskReceipt,
  type TurnMessage,
} from './contracts'
import { commandAction, Task, TaskDetail, type Command } from './domain'

const endpoints: Record<Action, string> = {
  [Action.Approve]: 'decisions',
  [Action.Reject]: 'decisions',
  [Action.Reconcile]: 'reconcile',
  [Action.Retry]: 'retry',
  [Action.Reverify]: 'reverify',
}

// 视图依赖这些方法，URL、传输格式和协议异常都由这一层处理。
export interface TaskApi {
  repositories(signal: AbortSignal): Promise<string[]>
  list(signal: AbortSignal): Promise<Task[]>
  get(id: number, signal: AbortSignal): Promise<TaskDetail>
  cost(id: number, signal: AbortSignal): Promise<TaskCost>
  submit(input: CreateTask): Promise<TaskReceipt>
  send(id: number, command: Command): Promise<TaskReceipt>
  timeline(id: number, signal: AbortSignal): Promise<TaskEvent[]>
  turn(id: number, turnId: string, signal: AbortSignal): Promise<TurnMessage[]>
}

const problem = z.object({
  detail: z.union([z.string(), z.array(z.object({ msg: z.string() }))]),
})
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(status ? `HTTP ${status} · ${message}` : message)
  }
}

export class PythonTaskApi implements TaskApi {
  private readonly path = '/api/tasks'

  private async request<T>(
    endpoint: string,
    schema: z.ZodType<T>,
    signal?: AbortSignal,
    body?: CreateTask | Command,
  ): Promise<T> {
    const timeout = AbortSignal.timeout(15000)
    let response: Response
    let result: unknown
    try {
      response = await fetch(this.path + endpoint, {
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
        cache: 'no-store',
        ...(body && {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
      })
      result = await response.json().catch(() => null)
    } catch {
      throw new ApiError(
        0,
        timeout.aborted ? '请求超时，请重试' : '无法连接任务服务，请检查 FastAPI',
      )
    }
    if (!response.ok) {
      const error = problem.safeParse(result)
      const reason = error.success ? error.data.detail : '无法访问任务服务，请检查 FastAPI'
      throw new ApiError(
        response.status,
        typeof reason === 'string' ? reason : reason.map((x) => x.msg).join('、'),
      )
    }
    const parsed = schema.safeParse(result)
    if (!parsed.success) throw new ApiError(0, '任务服务返回的数据格式不符合接口定义')
    return parsed.data
  }

  repositories(signal: AbortSignal) {
    return this.request('/repositories', z.array(gitAddress), signal)
  }

  async list(signal: AbortSignal) {
    // 服务端分页，全量读取后再做看板分组和本地筛选。按主键去重应对分页期间的更新。
    const tasks = new Map<number, Task>()
    let offset = 0
    while (true) {
      const params = new URLSearchParams({ limit: '100', offset: String(offset) })
      const batch = await this.request('?' + params, page, signal)
      for (const item of batch.items) tasks.set(item.run_id, new Task(item))
      if (batch.next_offset === null) return [...tasks.values()]
      if (batch.next_offset <= offset) throw new ApiError(0, '任务分页位置异常')
      offset = batch.next_offset
    }
  }

  async get(id: number, signal: AbortSignal) {
    const task = await this.request('/' + id, detail, signal)
    if (task.run_id !== id) throw new ApiError(0, '返回的任务编号与请求不一致')
    return new TaskDetail(task)
  }

  async cost(id: number, signal: AbortSignal) {
    const report = await this.request(`/${id}/cost`, taskCost, signal)
    if (report.run_id !== id) throw new ApiError(0, '费用报告与当前任务不匹配')
    return report
  }

  submit(input: CreateTask) {
    const { request_id, ...fields } = input
    return this.request('', receipt, undefined, { ...taskInput.parse(fields), request_id })
  }

  send(id: number, command: Command) {
    const action = endpoints[commandAction(command)]
    return this.request(`/${id}/${action}`, receipt, undefined, command)
  }

  async timeline(id: number, signal: AbortSignal) {
    const history: TaskEvent[] = []
    let after = 0
    const limit = 100
    while (true) {
      const query = new URLSearchParams({ after_seq: String(after), limit: String(limit) })
      const batch = await this.request(`/${id}/events?${query}`, events, signal)
      for (const event of batch) {
        if (event.seq !== after + 1) throw new ApiError(0, '时间线序号不连续，请刷新任务')
        history.push(event)
        after = event.seq
      }
      if (batch.length < limit) return history
    }
  }

  turn(id: number, turnId: string, signal: AbortSignal) {
    return this.request(`/${id}/turns/${encodeURIComponent(turnId)}/messages`, messages, signal)
  }
}

export const taskApi: TaskApi = new PythonTaskApi()
