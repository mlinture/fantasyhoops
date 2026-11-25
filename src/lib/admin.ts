import { useEffect, useState } from 'react'
import { adminSession } from './api'

/** Whether this browser has an admin session (admin-only controls stay hidden otherwise). */
export function useAdmin(): { admin: boolean; refresh: () => void } {
  const [admin, setAdmin] = useState(false)
  const [n, setN] = useState(0)
  useEffect(() => {
    const ctl = new AbortController()
    adminSession(ctl.signal).then((r) => setAdmin(r.admin)).catch(() => setAdmin(false))
    return () => ctl.abort()
  }, [n])
  return { admin, refresh: () => setN((x) => x + 1) }
}
