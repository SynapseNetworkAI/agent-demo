import { useState, useCallback, useEffect, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowDownWideNarrow,
  Check,
  ChevronDown,
  CircleHelp,
  ClipboardCheck,
  FolderGit2,
  GitPullRequest,
  Kanban,
  List,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { Board } from './Board'
import { CopyDialog, CreateDialog, Details, Help } from './Dialogs'
import { agents, kinds, priorities, blank, Lane, repository, type Task } from './domain'
import type { TaskInput, TaskReceipt } from './contracts'
import { taskApi } from './data'
import { useResource } from './useResource'
import './style.css'
import './dialogs.css'

enum Page {
  Tasks,
  Review,
  Delivery,
}
enum Sort {
  Updated,
  Priority,
  Number,
}
enum Menu {
  Closed,
  Filter,
  Sort,
}
const nav = ['任务看板', '验收中心', '交付记录']
const navIcons = [Kanban, ClipboardCheck, GitPullRequest]
const filters = {
  kind: { title: '任务类型', values: kinds },
  priority: { title: '优先级', values: priorities },
  agent: { title: '执行角色', values: agents },
}
const sortNames = ['最近更新', '优先级', '任务编号']
const cleared = { kind: '', priority: '', agent: '' }
const loadTasks = (signal: AbortSignal) => taskApi.list(signal)
function App() {
  const board = useResource(loadTasks, 15000)
  const tasks = board.data ?? []
  const [time, setTime] = useState(Date.now)
  const [page, setPage] = useState(Page.Tasks)
  const [list, setList] = useState(false)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState(cleared)
  const [sort, setSort] = useState(Sort.Updated)
  const [menu, setMenu] = useState(Menu.Closed)
  const [detail, setDetail] = useState<number>()
  const [form, setForm] = useState<TaskInput>()
  const [help, setHelp] = useState(false)
  const [message, toast] = useState('')
  const [copyId, setCopyId] = useState<number>()
  const search = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const timer = setInterval(() => setTime(Date.now()), 15000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => {
    if (!message) return
    const id = setTimeout(() => toast(''), 2700)
    return () => clearTimeout(id)
  }, [message])
  useEffect(() => {
    function keys(e: KeyboardEvent) {
      if (document.querySelector('dialog[open]')) return
      if (e.key === 'Escape') setMenu(Menu.Closed)
      if (e.target instanceof HTMLInputElement || e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === '/') {
        e.preventDefault()
        search.current?.focus()
      }
      if (e.key === 'n') {
        setForm(blank)
        setMenu(Menu.Closed)
      }
    }
    window.addEventListener('keydown', keys)
    return () => window.removeEventListener('keydown', keys)
  }, [])
  function changePage(p: Page) {
    setPage(p)
    setQuery('')
    setFilter(cleared)
    setMenu(Menu.Closed)
  }
  function created(receipt: TaskReceipt) {
    setForm(undefined)
    setSort(Sort.Updated)
    changePage(Page.Tasks)
    board.refresh()
    setDetail(receipt.run_id)
  }
  const copy = useCallback((data: TaskInput) => {
    setCopyId(undefined)
    setForm(data)
  }, [])
  const keys = Object.keys(filters) as (keyof typeof filters)[]
  const count = Object.values(filter).filter(Boolean).length
  const visible = tasks
    .filter((t) => {
      if (
        (page === Page.Review && t.state.lane !== Lane.Review) ||
        (page === Page.Delivery && !t.delivered)
      )
        return false
      return keys.every((k) => !filter[k] || filter[k] === t.data[k]) && t.matches(query)
    })
    .sort(
      (a, b) =>
        (sort === Sort.Priority
          ? priorities.indexOf(a.data.priority) - priorities.indexOf(b.data.priority)
          : sort === Sort.Number
            ? b.id - a.id
            : 0) ||
        b.data.updated_at - a.data.updated_at ||
        b.id - a.id,
    )
  const reviews = tasks.filter((t) => t.state.lane === Lane.Review).length
  return (
    <>
      <header>
        <div className="shell topbar">
          <div className="brand">
            <img src="/mark.svg" alt="" width="36" height="36" />
            AgentFlow
          </div>
          <nav>
            {nav.map((name, i) => {
              const Icon = navIcons[i]
              return (
                <button
                  key={name}
                  className={i === page ? 'selected' : ''}
                  onClick={() => changePage(i)}
                >
                  <Icon size={17} />
                  {name}
                  {i === 1 && reviews > 0 && <small>{reviews}</small>}
                </button>
              )
            })}
          </nav>
          <div className="account">
            <button
              onClick={() => setHelp(true)}
              className="environment"
              data-connection={board.error ? 'error' : board.data ? 'ready' : 'loading'}
            >
              <i />
              {board.error ? '连接异常' : board.data ? '本地服务' : '连接中'}
            </button>
            <button className="icon-btn" onClick={() => setHelp(true)} aria-label="使用帮助">
              <CircleHelp size={19} />
            </button>
            <button
              className="icon-btn"
              onClick={board.refresh}
              aria-label="刷新看板"
              title="刷新看板"
            >
              <RefreshCw size={17} />
            </button>
          </div>
        </div>
      </header>
      <main className="shell">
        <div className="heading">
          <h1>{nav[page]}</h1>
          <span className="repo">
            <FolderGit2 size={16} />
            {repository}
          </span>
          <button className="primary" onClick={() => setForm(blank)}>
            <Plus size={18} />
            新建任务
          </button>
        </div>
        {board.error && (
          <div className="service-error" role="alert">
            {board.error}
            <button className="btn" onClick={board.refresh}>
              重新加载
            </button>
          </div>
        )}
        <div className="toolbar">
          <label className="search">
            <Search size={17} />
            <input
              ref={search}
              type="search"
              placeholder="搜索任务..."
              aria-label="搜索任务"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query ? (
              <button className="icon-btn" onClick={() => setQuery('')} aria-label="清空搜索">
                <X size={16} />
              </button>
            ) : (
              <kbd>/</kbd>
            )}
          </label>
          {menu !== Menu.Closed && <div className="dismiss" onClick={() => setMenu(Menu.Closed)} />}
          <div className="control">
            <button
              className={'btn ' + (count ? 'active' : '')}
              onClick={() => setMenu(Menu.Filter)}
            >
              <SlidersHorizontal size={15} />
              筛选{count > 0 && ` (${count})`}
            </button>
            {menu === Menu.Filter && (
              <div className="popover filters">
                <div>
                  <strong>筛选任务</strong>
                  <button onClick={() => setFilter(cleared)}>清空</button>
                </div>
                {keys.map((k) => (
                  <label key={k}>
                    {filters[k].title}
                    <select
                      aria-label={filters[k].title}
                      value={filter[k]}
                      onChange={(e) => setFilter({ ...filter, [k]: e.target.value })}
                    >
                      <option value="">全部</option>
                      {filters[k].values.map((v) => (
                        <option key={v}>{v}</option>
                      ))}
                    </select>
                  </label>
                ))}
                <button className="primary" onClick={() => setMenu(Menu.Closed)}>
                  查看 {visible.length} 个任务
                </button>
              </div>
            )}
          </div>
          <div className="control">
            <button className="btn" onClick={() => setMenu(Menu.Sort)}>
              <ArrowDownWideNarrow size={16} />
              {sortNames[sort]}
              <ChevronDown size={14} />
            </button>
            {menu === Menu.Sort && (
              <div className="popover sort">
                {sortNames.map((s, i) => (
                  <button
                    key={s}
                    onClick={() => {
                      setSort(i)
                      setMenu(Menu.Closed)
                    }}
                  >
                    {s}
                    {i === sort && <Check />}
                  </button>
                ))}
              </div>
            )}
          </div>
          {page === Page.Tasks && (
            <div className="switch">
              {['看板', '列表'].map((s, i) => (
                <button
                  key={s}
                  title={s}
                  aria-label={s + '视图'}
                  aria-pressed={!!i === list}
                  onClick={() => setList(!!i)}
                >
                  {i ? <List size={16} /> : <Kanban size={16} />}
                  <span>{s}</span>
                </button>
              ))}
            </div>
          )}
        </div>
        {!board.data && !board.error && (
          <div className="empty" role="status">
            正在读取任务…
          </div>
        )}
        {board.data && (
          <Board
            key={page + '-' + list}
            tasks={visible}
            now={time}
            list={list || page !== Page.Tasks}
            open={setDetail}
            create={(t) => (t ? setCopyId(t.id) : setForm(blank))}
            toast={toast}
            filtered={Boolean(count || query.trim())}
            reset={() => changePage(Page.Tasks)}
          />
        )}
      </main>
      {form && <CreateDialog initial={form} close={() => setForm(undefined)} created={created} />}
      {copyId !== undefined && (
        <CopyDialog id={copyId} close={() => setCopyId(undefined)} copy={copy} />
      )}
      {detail !== undefined && (
        <Details
          key={detail}
          id={detail}
          close={() => setDetail(undefined)}
          changed={board.refresh}
        />
      )}
      {help && <Help close={() => setHelp(false)} />}
      {message && (
        <div role="status" className="toast">
          {message}
        </div>
      )}
    </>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
