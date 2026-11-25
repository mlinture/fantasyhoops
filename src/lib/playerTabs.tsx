import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

// Players the user has open, shown as tabs across the top of the player page.
// Ids that no longer exist in the rankings are simply not shown (the strip filters them).
const MAX_TABS = 6
const KEY = 'fh.playerTabs.v2' // v2: numeric ids from the backend (v1 held sample-data slugs)

interface PlayerTabs {
  tabs: string[]
  open: (id: string) => void
  close: (id: string) => void
}

const Ctx = createContext<PlayerTabs | null>(null)

function load(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string').slice(-MAX_TABS) : []
  } catch {
    return []
  }
}

export function PlayerTabsProvider({ children }: { children: ReactNode }) {
  const [tabs, setTabs] = useState<string[]>(load)

  useEffect(() => {
    try {
      localStorage.setItem(KEY, JSON.stringify(tabs))
    } catch {
      /* storage unavailable */
    }
  }, [tabs])

  // Opening a seventh player drops the oldest tab.
  const open = useCallback((id: string) => {
    setTabs((t) => (t.includes(id) ? t : [...t, id].slice(-MAX_TABS)))
  }, [])
  const close = useCallback((id: string) => setTabs((t) => t.filter((x) => x !== id)), [])

  const value = useMemo(() => ({ tabs, open, close }), [tabs, open, close])
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function usePlayerTabs() {
  const c = useContext(Ctx)
  if (!c) throw new Error('usePlayerTabs outside PlayerTabsProvider')
  return c
}
