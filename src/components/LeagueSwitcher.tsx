import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useData, useSettings } from '../lib/settings'
import type { LeagueSummary } from '../lib/api'

const PLATFORM: Record<string, { name: string; color: string }> = {
  espn: { name: 'ESPN', color: '#d00' },
  sleeper: { name: 'Sleeper', color: '#14b8a6' },
}

function format(l: LeagueSummary) {
  if (l.scoring_type === 'points') return l.lock_in ? 'Points · lock-in' : 'Points'
  if (l.scoring_type === 'roto') return 'Roto'
  return 'Categories'
}

function Badge({ l }: { l: LeagueSummary }) {
  const p = l.source ? PLATFORM[l.source.platform] : null
  return (
    <span className="grid size-8 shrink-0 place-items-center rounded-lg text-[10px] font-extrabold text-white"
      style={{ background: p?.color ?? 'var(--color-line)' }}>
      {p ? p.name.slice(0, 1) : '?'}
    </span>
  )
}

/** The league everything on the site is about. Picked here, remembered across visits. */
export default function LeagueSwitcher() {
  const { leagues, switching } = useData()
  const { leagueId, setLeagueId, myTeams } = useSettings()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const current = leagues?.find((l) => l.league_id === leagueId)

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('pointerdown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])

  if (leagues && leagues.length === 0) {
    return (
      <Link to="/league" className="flex items-center gap-2 rounded-xl border border-dashed border-line px-3 py-1.5 text-sm font-semibold text-muted transition hover:border-accent hover:text-ink">
        <span className="text-base leading-none">+</span> Import a league
      </Link>
    )
  }
  if (!leagues?.length || !current) return null
  const teamName = (l: LeagueSummary) => {
    const id = myTeams[String(l.league_id)] ?? l.source?.my_team_id
    return l.teams?.find((t) => t.team_id === id)?.name
  }

  return (
    <div ref={ref} className="relative min-w-0">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex min-w-0 items-center gap-2 rounded-xl border border-line bg-panel py-1 pl-1 pr-2.5 text-sm transition hover:border-accent"
      >
        <span className="relative">
          <Badge l={current} />
          {switching && <span className="absolute -right-0.5 -top-0.5 size-2.5 animate-pulse rounded-full bg-accent" aria-label="Loading" />}
        </span>
        <span className="max-w-[9rem] truncate font-semibold sm:max-w-[12rem]">{current.name}</span>
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className={`shrink-0 text-muted transition ${open ? 'rotate-180' : ''}`} aria-hidden>
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {open && (
        <div role="listbox" aria-label="League" className="absolute left-0 top-full z-40 mt-2 w-[min(20rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-line bg-panel p-1.5 shadow-2xl">
          {leagues.map((l) => {
            const on = l.league_id === leagueId
            const team = teamName(l)
            return (
              <button
                key={l.league_id}
                role="option"
                aria-selected={on}
                onClick={() => { if (!on) setLeagueId(l.league_id); setOpen(false) }}
                className={`flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left transition ${on ? 'bg-accent-soft' : 'hover:bg-white/5'}`}
              >
                <Badge l={l} />
                <span className="min-w-0 flex-1">
                  <span className={`block truncate text-sm font-semibold ${on ? 'text-accent' : ''}`}>{l.name}</span>
                  <span className="block truncate text-xs text-muted">
                    {[team, `${l.num_teams} teams`, format(l)].filter(Boolean).join(' · ')}
                  </span>
                </span>
                {on && (
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" className="shrink-0 text-accent" aria-hidden>
                    <path d="M5 12l5 5L20 7" />
                  </svg>
                )}
              </button>
            )
          })}
          <Link to="/league" onClick={() => setOpen(false)}
            className="mt-1 flex items-center gap-3 rounded-xl border-t border-line px-2.5 py-2.5 text-sm font-semibold text-muted hover:text-ink">
            <span className="grid size-8 place-items-center rounded-lg border border-dashed border-line text-lg">+</span>
            Add a league
          </Link>
        </div>
      )}
    </div>
  )
}
