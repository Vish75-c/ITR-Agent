import { useCallback, useEffect, useRef, useState } from 'react'

// Manual refreshes supersede older responses. Automatic polling can stop based on the latest data.
export function usePoll(load, { interval = 1000, active = true, deps = [] } = {}) {
  const [result, setResult] = useState({ data: null, error: null })
  const loadRef = useRef(load)
  const pending = useRef(null)

  useEffect(() => {
    loadRef.current = load
  }, [load])

  const refresh = useCallback(async () => {
    const request = Symbol()
    pending.current = request
    try {
      const data = await loadRef.current()
      if (pending.current === request) setResult({ data, error: null })
    } catch (error) {
      if (pending.current === request) setResult((current) => ({ ...current, error }))
    } finally {
      if (pending.current === request) pending.current = null
    }
  }, [])

  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    refresh()
    return () => { pending.current = null }
  }, [refresh, ...deps])

  const polling = typeof active === 'function' ? active(result.data) : active
  useEffect(() => {
    if (!polling) return
    const timer = setInterval(() => { if (pending.current === null) refresh() }, interval)
    return () => clearInterval(timer)
  }, [polling, interval, refresh])

  return { ...result, refresh }
}
