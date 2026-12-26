import { useState } from 'react'
import {
  ArrowRight,
  BookOpen,
  Bug,
  CheckCircle2,
  CircleDashed,
  CircleDotDashed,
  CircleX,
  Clock3,
  Copy,
  Diamond,
  Ellipsis,
  FlaskConical,
  GitPullRequest,
  Layers,
  Plus,
  SquareCheckBig,
  TriangleAlert,
  UserRoundCheck,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import { agents, columns, Lane, kinds, priorities, type Task } from './domain'
import { WorkflowState, type AgentRole } from './contracts'

const icons: Record<Lane, LucideIcon> = {
  [Lane.Pending]: CircleDashed,
  [Lane.Working]: CircleDotDashed,
  [Lane.Failed]: CircleX,
  [Lane.Review]: SquareCheckBig,
  [Lane.Done]: CheckCircle2,
}
const tags = [Diamond, Bug, Zap, BookOpen, FlaskConical]
export function Agent({ name }: { name: AgentRole }) {
  const index = agents.indexOf(name)
  return (
    <span className="agent">
      <svg
        viewBox="0 0 24 24"
        width="22"
        height="22"
        className={'bot a' + index}
        aria-hidden="true"
      >
        <rect width="24" height="24" rx="7" fill="currentColor" />
        <g fill="#1b1c2b">
          {index === 0 ? (
            <path d="M6 9V4h2v2h2v3h4V6h2V4h2v5z" />
          ) : index === 1 ? (
            <path d="M11 10V6H9V4h6v2h-2v4z" />
          ) : index === 2 ? (
            <path d="M7 10V5h3v5h4V5h3v5z" />
          ) : (
            <path d="M7 9V6h10v3z" />
          )}
          <rect x="5" y="8" width="14" height="10" rx={index % 2 ? 4 : 2} />
          <path d="M3 11h2v5H3zm16 0h2v5h-2z" />
        </g>
        <path
          fill="currentColor"
          d={index === 3 ? 'M7 12h4v2H7zm6 0h4v2h-4z' : 'M8 11h2.4v4H8zm5.6 0H16v4h-2.4z'}
        />
      </svg>
      {name}
    </span>
  )
}
export function KindTag({ task: t }: { task: Task }) {
  const i = kinds.indexOf(t.data.kind),
    Icon = tags[i]
  return (
    <span className={'tag k' + i}>
      <Icon size={13} />
      {t.data.kind}
    </span>
  )
}
function Priority({ task: t }: { task: Task }) {
  return (
    <span
      className={'priority p' + priorities.indexOf(t.data.priority)}
      role="img"
      aria-label={t.data.priority + '优先级'}
      title={t.data.priority + '优先级'}
    >
      <i />
      <i />
      <i />
    </span>
  )
}

function Outcome({ task: t }: { task: Task }) {
  if (t.delivered)
    return (
      <span className="pr">
        <GitPullRequest size={14} />
        已交付
      </span>
    )
  if (t.data.status === WorkflowState.WaitingApproval)
    return (
      <div className="review">
        <UserRoundCheck size={14} />
        {t.state.label}
        <span>
          查看报告 <ArrowRight size={13} />
        </span>
      </div>
    )
  if (t.state.lane === Lane.Pending) return null
  const Icon = t.cancelled
    ? CircleX
    : t.data.status === WorkflowState.Unknown
      ? TriangleAlert
      : icons[t.state.lane]
  return (
    <span className="notice">
      <Icon size={14} />
      <span>{t.state.lane === Lane.Failed && t.data.error ? t.data.error : t.state.label}</span>
    </span>
  )
}
export interface BoardProps {
  list: boolean
  tasks: Task[]
  now: number
  open: (id: number) => void
  create: (from?: Task) => void
  toast: (message: string) => void
  reset: () => void
  filtered: boolean
}
export function Board(props: BoardProps) {
  const { tasks, now, list, open, create, toast, reset } = props
  const [menu, setMenu] = useState<number>()
  function card(t: Task) {
    const Icon = t.cancelled ? CircleX : icons[t.state.lane]
    return (
      <article className="task" data-lane={t.tone} key={t.id} data-task={t.code}>
        <button
          className="open-card"
          aria-label={t.code + ' ' + t.data.title}
          onClick={() => open(t.id)}
        />
        <div className="card-top">
          <Priority task={t} />
          <span className="id">{t.code}</span>
        </div>
        <div className="task-title">{t.data.title}</div>
        <div className="labels">
          <KindTag task={t} />
          {t.delivered && <Outcome task={t} />}
        </div>
        {list && (
          <span className="list-status">
            <Icon size={16} />
            {t.state.label}
          </span>
        )}
        {!t.delivered && <Outcome task={t} />}
        <div className="meta">
          <Agent name={t.data.agent} />
          <span className="time">
            <Clock3 size={13} />
            {t.updatedAgo(now)}
          </span>
        </div>
        <button
          className="icon-btn more"
          aria-label={t.code + ' 更多操作'}
          onClick={() => setMenu(t.id)}
        >
          <Ellipsis size={18} />
        </button>
        {t.id === menu && (
          <>
            <div className="dismiss" onClick={() => setMenu(undefined)} />
            <div
              className="popover task-menu"
              onClick={() => setMenu(undefined)}
              onKeyDown={(e) => e.key === 'Escape' && setMenu(undefined)}
            >
              <button autoFocus onClick={() => open(t.id)}>
                <Layers />
                查看详情
              </button>
              <button onClick={() => create(t)}>
                <Plus />
                以此新建
              </button>
              <button
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(t.code)
                    toast('已复制任务编号')
                  } catch {
                    toast('任务编号 ' + t.code)
                  }
                }}
              >
                <Copy />
                复制编号
              </button>
            </div>
          </>
        )}
      </article>
    )
  }
  if (!tasks.length && (props.filtered || list))
    return (
      <div className="empty">
        <Layers size={32} />
        <strong>{props.filtered ? '没有符合条件的任务' : '这里还没有任务'}</strong>
        <button onClick={reset}>返回全部任务</button>
      </div>
    )
  if (list) return <div className="list">{tasks.map(card)}</div>
  return (
    <div className="board">
      {Object.values(Lane).map((lane) => {
        const group = tasks.filter((t) => t.state.lane === lane)
        const Icon = icons[lane]
        const title = lane === Lane.Done && group.some((t) => t.cancelled) ? '已结束' : columns[lane]
        return (
          <section key={lane} className="column" data-lane={lane} aria-label={title}>
            <div className="column-head">
              <Icon size={18} strokeWidth={2.35} />
              <h2>{title}</h2>
              <span>{group.length}</span>
              {lane === Lane.Pending && (
                <button className="icon-btn" aria-label="添加任务" onClick={() => create()}>
                  <Plus size={17} />
                </button>
              )}
            </div>
            {group.map(card)}
            {lane === Lane.Pending ? (
              <button className="add" onClick={() => create()}>
                <Plus size={16} />
                新建任务
              </button>
            ) : (
              !group.length && <div className="no-cards">暂无任务</div>
            )}
          </section>
        )
      })}
    </div>
  )
}
