// Two small React hooks used by every page.

import { useCallback, useEffect, useRef, useState } from 'react'

/** How often pages that show activity ask for news, so it appears within about a second. */
export const LIVE_MS = 1000

/**
 * Load data now and then again every `intervalMs` while the browser tab is visible.
 * Never runs two requests at once, ignores answers that arrive after the page
 * was left, and keeps the last good data when a refresh fails.
 * Returns { data, error, loading, reload }.
 */
export function usePolling(loader, intervalMs, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: true })
  const busy = useRef(false)
  const alive = useRef(true)
  const loaderRef = useRef(loader)
  loaderRef.current = loader

  const reload = useCallback(async () => {
    if (busy.current) return
    busy.current = true
    try {
      const data = await loaderRef.current()
      if (alive.current) setState({ data, error: null, loading: false })
    } catch (error) {
      if (alive.current) setState((old) => ({ data: old.data, error, loading: false }))
    } finally {
      busy.current = false
    }
  }, [])

  useEffect(() => {
    alive.current = true
    reload()
    let timer = null
    if (intervalMs) {
      timer = setInterval(() => {
        if (document.visibilityState === 'visible') reload()
      }, intervalMs)
    }
    return () => {
      alive.current = false
      if (timer) clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, reload, ...deps])

  return { ...state, reload }
}

/**
 * Wrap a button action: tracks "working" (to disable the button) and the
 * message to show afterwards. run(fn) calls fn(); its result text becomes a
 * success message, a thrown error becomes an error message.
 * Returns { working, message, error, run, clear }.
 */
export function useAction() {
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const run = useCallback(async (fn) => {
    setWorking(true)
    setMessage('')
    setError('')
    try {
      const result = await fn()
      setMessage(typeof result === 'string' ? result : '')
      return true
    } catch (caught) {
      setError(caught && caught.message ? caught.message : 'Something went wrong.')
      return false
    } finally {
      setWorking(false)
    }
  }, [])

  const clear = useCallback(() => {
    setMessage('')
    setError('')
  }, [])

  return { working, message, error, run, clear }
}
