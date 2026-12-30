import { useCallback, useEffect, useState } from 'react'
import { ApiError } from './data'

export function errorMessage(error: unknown) {
  return error instanceof ApiError ? error.message : '无法处理任务数据，请检查表单和接口'
}

// 资源切换或弹窗关闭时中止旧请求，避免较晚到达的响应覆盖当前界面。
// 自动刷新只重新读取后端，不在浏览器中推进工作流或重发写入。
export function useResource<T>(load: (signal: AbortSignal) => Promise<T>, interval = 0) {
  const [data, setData] = useState<T>()
  const [error, setError] = useState('')
  const [generation, setGeneration] = useState(0)
  const refresh = useCallback(() => setGeneration((n) => n + 1), [])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    async function read() {
      try {
        const result = await load(signal)
        if (!signal.aborted) {
          setData(result)
          setError('')
        }
      } catch (failure) {
        if (!signal.aborted) setError(errorMessage(failure))
      }
      if (!signal.aborted && interval) timer = window.setTimeout(read, interval)
    }
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [load, interval, generation])
  return { data, error, refresh }
}
