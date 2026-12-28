import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CircleX,
  Clock3,
  GitBranch,
  GitPullRequest,
  RotateCw,
  Terminal,
  X,
} from 'lucide-react'
import { Agent, KindTag } from './Board'
import { CostBreakdown, CostStatus } from './CostBreakdown'
import {
  Action,
  DeliveryStatus,
  gitAddress,
  MessageRole,
  StepKind,
  StepStatus,
  Verdict,
  taskInput,
  type TaskInput,
  type TaskReceipt,
  type TurnMessage,
  type VerificationReport,
} from './contracts'
import { ApiError, taskApi } from './data'
import { agents, commandAction, kinds, purposeNames, phases, priorities, Task, TaskDetail, type Command } from './domain'
import { errorMessage, useResource } from './useResource'

interface DialogProps {
  label: string
  close: () => void
  children: ReactNode
  wide?: boolean
  busy?: boolean
}

// native dialog 负责背景不可操作和键盘焦点约束。卸载前先关闭，焦点回到原触发按钮。
function Modal({ label, close, children, wide, busy }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const backdropPointer = useRef<number | null>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={label}
      className={wide ? 'task-modal' : undefined}
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) close()
      }}
      // 拖选文字时如果在弹窗外松手，浏览器可能把 click 派发给共同祖先 dialog。
      // 只接受同一指针在遮罩上按下、松开的点击，避免复制文字时丢掉整份表单。
      onPointerDown={(e) => {
        backdropPointer.current =
          !busy && e.button === 0 && e.target === e.currentTarget ? e.pointerId : null
      }}
      onPointerUp={(e) => {
        if (backdropPointer.current !== e.pointerId || e.target !== e.currentTarget) {
          backdropPointer.current = null
        }
      }}
      onPointerCancel={() => {
        backdropPointer.current = null
      }}
      onClick={(e) => {
        const clickedBackdrop = backdropPointer.current !== null && e.target === e.currentTarget
        backdropPointer.current = null
        if (clickedBackdrop && !busy) close()
      }}
    >
      <div className="dialog-content">
        <div className="dialog-top">
          <strong>{label}</strong>
          <button aria-label="关闭" className="icon-btn" disabled={busy} onClick={close}>
            <X size={19} />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  )
}

function LoadState({ error, refresh }: { error: string; refresh: () => void }) {
  if (!error) return <p role="status">正在读取…</p>
  return (
    <div className="service-error" role="alert">
      {error}
      <button className="btn" onClick={refresh}>
        <RotateCw size={14} />
        重试
      </button>
    </div>
  )
}

function useDetail(id: number, interval = 0) {
  const load = useCallback((signal: AbortSignal) => taskApi.get(id, signal), [id])
  return useResource(load, interval)
}

// 列表只有摘要。以此新建时重新读取原始条件，避免拿卡片标题冒充完整任务。
export function CopyDialog({
  id,
  close,
  copy,
}: {
  id: number
  close: () => void
  copy: (data: TaskInput) => void
}) {
  const { data, error, refresh } = useDetail(id)
  useEffect(() => {
    if (data) copy(data.copyInput())
  }, [data, copy])
  return (
    <Modal label="以此新建" close={close}>
      <div className="dialog-body">
        <LoadState error={error} refresh={refresh} />
      </div>
    </Modal>
  )
}

const options = [
  ['kind', '任务类型', kinds],
  ['priority', '优先级', priorities],
  ['agent', '执行角色', agents],
] as const

const loadRepositories = (signal: AbortSignal) => taskApi.repositories(signal)

export function CreateDialog({
  initial,
  close,
  created,
}: {
  initial: TaskInput
  close: () => void
  created: (receipt: TaskReceipt) => void
}) {
  const [data, setData] = useState(initial)
  const repos = useResource(loadRepositories)
  const touched = useRef(false)
  useEffect(() => {
    const first = repos.data?.[0]
    if (first && !touched.current) setData((d) => d.repository ? d : { ...d, repository: first })
  }, [repos.data])
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<string | null>(null)
  const valid = taskInput.safeParse(data).success
  function edit(changes: Partial<TaskInput>) {
    setData({ ...data, ...changes })
    request.current = null
    setError('')
  }
  async function submit() {
    if (submitting || !valid) return
    setSubmitting(true)
    setError('')
    // 同一份表单重试沿用原 ID。只有服务端确认受理后才打开详情，卡片完全由查询返回。
    request.current ??= crypto.randomUUID()
    try {
      created(await taskApi.submit({ ...data, request_id: request.current }))
    } catch (failure) {
      setError(errorMessage(failure))
      setSubmitting(false)
    }
  }
  return (
    <Modal label="新建任务" close={close} busy={submitting}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
      >
        <div className="dialog-body fields">
          <label>
            任务标题
            <input
              required
              maxLength={100}
              disabled={submitting}
              placeholder="例如，给工具调用增加超时处理"
              value={data.title}
              onChange={(e) => edit({ title: e.target.value })}
            />
          </label>
          <label>
            验收条件
            <textarea
              required
              maxLength={800}
              rows={4}
              disabled={submitting}
              placeholder="描述预期行为、边界条件与禁止的操作"
              value={data.criteria}
              onChange={(e) => edit({ criteria: e.target.value })}
            />
          </label>
          <div className="row">
            {options.map(([key, label, values]) => (
              <label key={key}>
                {label}
                <select
                  value={data[key]}
                  disabled={submitting}
                  onChange={(e) => edit({ [key]: e.target.value })}
                >
                  {values.map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <div className="row repo-fields">
            <label>
              Git 仓库地址
              <input
                required
                maxLength={240}
                disabled={submitting}
                value={data.repository}
                autoComplete="off"
                list="registered-repositories"
                placeholder="https://github.com/owner/repo.git"
                onChange={(e) => {
                  touched.current = true
                  edit({ repository: e.target.value })
                }}
              />
              <datalist id="registered-repositories">
                {repos.data?.map((url) => <option key={url} value={url} />)}
              </datalist>
            </label>
            <label>
              目标分支
              <input
                required
                maxLength={200}
                disabled={submitting}
                value={data.target_branch}
                onChange={(e) => edit({ target_branch: e.target.value })}
              />
            </label>
          </div>
          {repos.error && <LoadState error={repos.error} refresh={repos.refresh} />}
          {data.repository && !gitAddress.safeParse(data.repository).success &&
            <small className="warn">请填写完整的 GitHub HTTPS 或 SSH 地址，不要包含访问令牌。</small>}
          {data.target_branch && !taskInput.shape.target_branch.safeParse(data.target_branch).success &&
            <small className="warn">请填写有效的目标分支短名。</small>}
          <small>
            目标分支不存在时，Worker 会在远端从 master 创建，若无 master 则从 main 创建。
            验收通过后自动创建草稿 PR，不自动合并。
          </small>
          {error && (
            <p className="warn" role="alert">
              {error}
            </p>
          )}
        </div>
        <footer>
          <button className="btn" type="button" disabled={submitting} onClick={close}>
            取消
          </button>
          <button className="primary" disabled={!valid || submitting}>
            {submitting ? '正在提交…' : '提交任务'}
            <ArrowRight size={16} />
          </button>
        </footer>
      </form>
    </Modal>
  )
}

const stepNames: Record<StepKind, string> = {
  [StepKind.Execute]: '执行',
  [StepKind.Verify]: '验收',
  [StepKind.Deliver]: '交付',
  [StepKind.Reconcile]: '核对',
}
const stepStatuses: Record<StepStatus, string> = {
  [StepStatus.Pending]: '等待领取',
  [StepStatus.Running]: '处理中',
  [StepStatus.Succeeded]: '已完成',
  [StepStatus.Failed]: '失败',
}
const reportLabels: Record<Verdict, string> = {
  [Verdict.Pass]: '通过',
  [Verdict.Fail]: '未通过',
  [Verdict.Inconclusive]: '证据不足',
}
const actions: Record<Action, string> = {
  [Action.Retry]: '手动重试',
  [Action.Reverify]: '重新验收',
  [Action.Approve]: '批准并申请草稿 PR',
  [Action.Reject]: '拒绝',
  [Action.Reconcile]: '核对原草稿',
}

const detailInterval = 8000

function TaskCosts({ id }: { id: number }) {
  // 计量可以在任务版本不变时补齐。只在打开详情时轮询，费用接口失败也能继续看任务动态。
  const load = useCallback((signal: AbortSignal) => taskApi.cost(id, signal), [id])
  const { data, error, refresh } = useResource(load, detailInterval)
  return (
    <section className="task-cost" aria-label="模型用量与费用">
      <h3>
        模型用量与费用
        {data && !error && <CostStatus summary={data.summary} />}
      </h3>
      {data && !error
        ? <CostBreakdown report={data} />
        : <LoadState error={error} refresh={refresh} />}
    </section>
  )
}

function Timeline({ id }: { id: number }) {
  const load = useCallback((signal: AbortSignal) => taskApi.timeline(id, signal), [id])
  const { data, error, refresh } = useResource(load)
  if (!data || error) return <LoadState error={error} refresh={refresh} />
  return (
    <ol className="events">
      {data.map((item) => (
        <li key={item.event_id}>
          <Clock3 size={15} />
          <span>{item.detail}</span>
          <time dateTime={new Date(item.created_at).toISOString()}>
            {new Date(item.created_at).toLocaleString('zh-CN', { hour12: false })}
          </time>
        </li>
      ))}
    </ol>
  )
}

const previewLines = 10

function MessageTrace({ message }: { message: TurnMessage }) {
  const contentId = useId()
  const content = useRef<HTMLSpanElement>(null)
  const [expanded, setExpanded] = useState(false)
  const [long, setLong] = useState(false)
  const Body = message.call_id ? 'pre' : 'p'
  const toolResult = message.role === MessageRole.Tool
  const empty = message.call_id ? (toolResult ? '（无文本输出）' : '（无参数）') : ''

  useLayoutEffect(() => {
    const text = content.current!
    // 文件路径和长命令在窄屏上会自动换行。测量不含边框和内边距的正文，按实际显示行数判断。
    const measure = () => {
      const lineHeight = parseFloat(getComputedStyle(text).lineHeight)
      setLong(Math.round(text.scrollHeight / lineHeight) > previewLines)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(text)
    return () => observer.disconnect()
  }, [message.text])

  return (
    <div className="trace">
      <div className="trace-heading">
        <div>
          <b>
            {message.role} {message.tool_name}
            {message.call_id && (toolResult ? ' · 返回结果' : ' · 调用参数')}
          </b>
          {message.call_id && <small>{message.call_id}</small>}
        </div>
        {long && (
          <button
            type="button"
            className="trace-toggle"
            aria-expanded={expanded}
            aria-controls={contentId}
            onClick={(event) => {
              const button = event.currentTarget
              setExpanded(!expanded)
              // 从长输出中途折叠时，标题会解除吸顶。等布局更新后让按钮留在视野内。
              if (expanded) requestAnimationFrame(() => button.scrollIntoView({ block: 'nearest' }))
            }}
          >
            {expanded ? '折叠' : '展开'}
            {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
          </button>
        )}
      </div>
      <Body>
        <span
          id={contentId}
          ref={content}
          className="trace-text"
          style={{ maxHeight: long && !expanded ? `${previewLines}lh` : undefined }}
        >
          {message.text || empty}
        </span>
      </Body>
    </div>
  )
}

function Messages({ id, turn }: { id: number; turn: string }) {
  const load = useCallback((signal: AbortSignal) => taskApi.turn(id, turn, signal), [id, turn])
  const { data, error, refresh } = useResource(load)
  if (!data || error) return <LoadState error={error} refresh={refresh} />
  if (data.length === 0) {
    return <p>未找到本轮可展示的会话原文。执行结果仍可在任务动态中查看。</p>
  }
  return data.map((message) => <MessageTrace key={message.position} message={message} />)
}

function Turn({ id, turn }: { id: number; turn: string }) {
  const [opened, setOpened] = useState(false)
  return (
    <details onToggle={(e) => setOpened(e.currentTarget.open)}>
      <summary>查看本轮消息</summary>
      {opened && <Messages id={id} turn={turn} />}
    </details>
  )
}

function Report({ report, title }: { report: VerificationReport; title: string }) {
  return (
    <section aria-label={title}>
      <h3>
        {title} · {reportLabels[report.verdict]}
        <small>{new Date(report.created_at).toLocaleString('zh-CN', { hour12: false })}</small>
      </h3>
      {report.diagnosis && <p>{report.diagnosis}</p>}
      {report.checks.map((check, i) => (
        <div className="check" key={i}>
          {check.passed ? <CheckCircle2 size={16} /> : <CircleX size={16} className="failed" />}
          <span>{check.label}</span>
        </div>
      ))}
    </section>
  )
}

function Summary({ task }: { task: TaskDetail }) {
  const t = task.data
  const { phase, label } = task.state
  const step = t.steps.at(-1)
  return (
    <>
      <div className="labels">
        <KindTag task={task} />
        <span className="state" data-lane={task.tone}>{label}</span>
        <small>{t.priority}优先级</small>
      </div>
      <h2>{t.title}</h2>
      <div className="meta">
        <Agent name={t.agent} />
        <span>
          <GitBranch size={15} />
          {t.repository} · {t.source_branch && t.source_branch + ' → '}
          {t.target_branch}
        </span>
      </div>
      {phase !== null && (
        <div className="steps" aria-label="执行流程">
          {phases.map((name, i) => (
            <div key={name} className={i < phase ? 'done' : i === phase ? 'current' : ''}>
              <span>{i < phase ? <Check size={13} /> : i + 1}</span>
              {name}
            </div>
          ))}
        </div>
      )}
      <h3>验收条件</h3>
      <p>{t.criteria}</p>
      {t.error && (
        <div className="warn failure-reason">
          <strong>
            {t.step_status === StepStatus.Pending ? '上次失败原因' : '步骤诊断'}
            {step && step.step_id === t.step && ' · ' + stepNames[step.kind]}
          </strong>
          <p>{t.error}</p>
          {task.allows(Action.Retry) && <p>解决问题后，点击「手动重试」将原步骤重新排队。</p>}
        </div>
      )}
      {t.delivery?.status === DeliveryStatus.Confirmed && t.delivery.pr_number && (
        <div className="draft">
          <GitPullRequest size={17} />
          {t.delivery.pr_url && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+$/.test(t.delivery.pr_url)
            ? <a href={t.delivery.pr_url} target="_blank" rel="noopener noreferrer">打开草稿 PR #{t.delivery.pr_number} ↗</a>
            : <>草稿 PR #{t.delivery.pr_number}</>}
        </div>
      )}
      <section aria-label="验收版本">
        <h3>验收版本</h3>
        <dl className="verification-refs">
          <dt>基线 SHA</dt><dd><code>{t.base_sha ?? '尚无基线记录'}</code></dd>
          <dt>候选 SHA</dt><dd><code>{t.candidate_sha ?? '等待提交'}</code></dd>
        </dl>
      </section>
      {t.diff && <pre className="diff">{t.diff}</pre>}
      {/* 重验排队时最新报告仍属于上一次验收，不能用它代表正在运行的步骤。 */}
      {t.report && <Report report={t.report} title={step?.kind === StepKind.Verify &&
        (step.status === StepStatus.Pending || step.status === StepStatus.Running)
        ? '上次验收' : '验收报告'} />}
      {t.previous_reports.length > 0 && (
        <details>
          <summary>同一候选的历史验收报告 · {t.previous_reports.length} 份</summary>
          {t.previous_reports.map((report) =>
            <Report key={report.report_id} report={report} title="历史验收" />)}
        </details>
      )}
      <TaskCosts id={task.id} />
      {t.last_seq > 0 && (
        <>
          <h3>任务动态</h3>
          <Timeline key={t.last_seq} id={task.id} />
        </>
      )}
      <details className="execution">
        <summary>执行记录 · {t.steps.length} 个步骤</summary>
        <small>Session　{t.session_id}</small>
        {t.steps.map((step) => (
          <div key={step.step_id} className="trace">
            <b>
              {step.purpose ? purposeNames[step.purpose] : stepNames[step.kind]} · {step.step_id}
            </b>
            <small>{stepStatuses[step.status]}</small>
            {step.error && <p>{step.error}</p>}
            {step.turn_id && <Turn id={task.id} turn={step.turn_id} />}
          </div>
        ))}
      </details>
    </>
  )
}

export function Details({
  id,
  close,
  changed,
}: {
  id: number
  close: () => void
  changed: () => void
}) {
  const [command, setCommand] = useState<Command>()
  const [accepted, setAccepted] = useState<TaskReceipt>()
  const [sending, setSending] = useState(false)
  const [failure, setFailure] = useState('')
  const { data: task, error, refresh } = useDetail(id, command ? 0 : detailInterval)
  const stale = command && task && task.data.version !== command.expected_version
  async function confirm() {
    if (!command || sending || stale || error) return
    setSending(true)
    setFailure('')
    try {
      const receipt = await taskApi.send(id, command)
      // 刷新期间旧快照还在屏幕上。先隐藏动作，避免再次生成新的请求编号。
      setAccepted(receipt)
      setCommand(undefined)
      changed()
      refresh()
    } catch (reason) {
      setFailure(errorMessage(reason))
      if (reason instanceof ApiError && reason.status === 409) {
        setCommand(undefined)
        changed()
        refresh()
      }
    } finally {
      setSending(false)
    }
  }
  return (
    <Modal label={`${Task.codeOf(id)} / 任务详情`} close={close} busy={sending} wide>
      <div className="dialog-body detail">
        {(!task || error) && <LoadState error={error} refresh={refresh} />}
        {task && <Summary task={task} />}
        {failure && (
          <p role="alert" className="warn">
            {failure}
          </p>
        )}
      </div>
      {command ? (
        <div className="confirm">
          <strong>{actions[commandAction(command)]}</strong>
          <p>
            {stale
              ? '任务版本已变化，请返回重新核对。'
              : 'decision' in command
                ? command.candidate_sha
                : 'operation_id' in command
                  ? command.operation_id
                  : 'candidate_sha' in command
                    ? `重新验收原提交 ${command.candidate_sha}，通过后自动推送并创建草稿 PR。`
                    : '确认重试失败的步骤？原任务和失败记录会保留。Worker 领取前会重新检查模型。'}
          </p>
          <footer>
            <button
              className="btn"
              disabled={sending}
              onClick={() => {
                setFailure('')
                setCommand(undefined)
              }}
            >
              返回
            </button>
            <button
              className="primary"
              disabled={sending || stale || Boolean(error)}
              onClick={confirm}
            >
              确认
            </button>
          </footer>
        </div>
      ) : (
        <footer>
          <button className="btn" onClick={close}>
            关闭详情
          </button>
          {task &&
            !error &&
            (!accepted || task.data.version >= accepted.version) &&
            Object.values(Action)
              .filter((action) => task.allows(action))
              .map((action) => (
                <button
                  key={action}
                  className={action === Action.Reject ? 'btn danger' : 'primary'}
                  onClick={() => {
                    setFailure('')
                    setCommand(task.command(action))
                  }}
                >
                  {actions[action]}
                </button>
              ))}
        </footer>
      )}
    </Modal>
  )
}

export function Help({ close }: { close: () => void }) {
  return (
    <Modal label="使用帮助" close={close}>
      <div className="dialog-body help">
        <h3>
          <Terminal size={17} />
          agent-demo / agent-workflow
        </h3>
        <p>提交后，任务保存在本机 SQLite。打开卡片可以查看验收条件、模型用量与费用、任务动态和执行记录。</p>
        <p>提交或手动重试后，任务等待 Worker 领取。重试会保留原任务和失败记录。</p>
        <p>
          <kbd>N</kbd> 新建任务　 <kbd>/</kbd> 搜索　 <kbd>Esc</kbd> 关闭
        </p>
      </div>
      <footer>
        <button className="primary" onClick={close}>
          知道了
        </button>
      </footer>
    </Modal>
  )
}
