import { useEffect, useState } from 'react'

// Client-side caching (D69/D70): the last good copy of server data, in memory for this tab and in localStorage for
// the next visit. Pages show it at once and refresh it in the background, so navigating never blanks a panel.

const PREFIX = 'fh.cache.v2:' // bump when a cached payload's shape changes
const memory = new Map<string, unknown>()
try { // drop copies saved under older shapes
  for (const k of Object.keys(localStorage)) if (k.startsWith('fh.cache.') && !k.startsWith(PREFIX)) localStorage.removeItem(k)
} catch { /* storage unavailable */ }

export function cacheGet<T>(key: string): T | null {
  if (memory.has(key)) return memory.get(key) as T
  try {
    const raw = localStorage.getItem(PREFIX + key)
    if (!raw) return null
    const v = JSON.parse(raw) as T
    memory.set(key, v)
    return v
  } catch {
    return null
  }
}

export function cacheSet(key: string, value: unknown, persist = true): void {
  memory.set(key, value)
  if (!persist) return
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(value))
  } catch {
    // Over quota: drop the old copies and try once more.
    try {
      for (const k of Object.keys(localStorage)) if (k.startsWith(PREFIX)) localStorage.removeItem(k)
      localStorage.setItem(PREFIX + key, JSON.stringify(value))
    } catch { /* give up quietly: the memory copy still works */ }
  }
}

/**
 * Fetch `load` whenever `key` changes, showing the cached copy for `scope` (same league / team / scoring) meanwhile.
 * `key` = scope + the versions that make it stale (rosters, projections). Results are stored under `scope`, so a
 * revisit or a reload shows the last copy at once instead of a loading state.
 */
export function useCachedFetch<T>(key: string | null, scope: string | null, load: (signal: AbortSignal) => Promise<T>):
  { data: T | null; error: string | null; refreshing: boolean } {
  const store = scope ? `panel:${scope}` : null
  const [state, setState] = useState<{ key: string | null; scope: string | null; data: T | null; error: string | null }>(() => ({
    key: null, scope, data: store ? cacheGet<{ key: string; data: T }>(store)?.data ?? null : null, error: null,
  }))
  useEffect(() => {
    if (!key || !store) return
    // Show the saved copy at once, and always re-check in the background (the server caches these, so it's quick;
    // and a saved copy can predate a server update even when the projections haven't changed).
    const hit = cacheGet<{ key: string; data: T }>(store)
    if (hit) setState((s) => (s.scope === scope && s.data ? s : { key: null, scope, data: hit.data, error: null }))
    const ctl = new AbortController()
    load(ctl.signal)
      .then((data) => {
        setState({ key, scope, data, error: null })
        cacheSet(store, { key, data })
      })
      .catch((e: Error) => {
        if (e.name !== 'AbortError') setState((s) => ({ key, scope, data: s.scope === scope ? s.data : null, error: e.message }))
      })
    return () => ctl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  const sameScope = state.scope === scope
  const data = sameScope ? state.data : (store ? cacheGet<{ key: string; data: T }>(store)?.data ?? null : null)
  return { data, error: sameScope && state.key === key ? state.error : null, refreshing: Boolean(key) && state.key !== key }
}
