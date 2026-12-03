import { NavLink, Outlet, useLocation } from 'react-router-dom'
import ValueSourceSwitch from './ValueSourceSwitch'
import LeagueSwitcher from './LeagueSwitcher'
import { useData } from '../lib/settings'
import { formatAsOf } from '../lib/api'

const NAV = [
  { to: '/', label: 'Rankings', icon: 'M4 6h16M4 12h10M4 18h6' },
  { to: '/trade', label: 'Trade', icon: 'M7 7h13l-4-4M17 17H4l4 4' },
  { to: '/team', label: 'My Team', icon: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0' },
  { to: '/league', label: 'League', icon: 'M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M16 4v4M10 10v4M18 16v4' },
]

function Icon({ d }: { d: string }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d={d} />
    </svg>
  )
}

export default function Layout() {
  const { rankings, loading, error, switching, leagues } = useData()
  // Team pages need an imported league; until then the tab is shown grayed out and leads to the import page.
  const noLeague = leagues != null && leagues.length === 0
  const navTo = (to: string) => (noLeague && to === '/team' ? '/league' : to)
  const grayed = (to: string) => noLeague && to === '/team'
  // The trade calculator's three columns need more room than the other pages.
  const wide = useLocation().pathname.startsWith('/trade')
  return (
    <div className="min-h-dvh pb-24 md:pb-10">
      <header className="sticky top-0 z-30 border-b border-line/70 bg-bg/80 backdrop-blur-lg">
        <div className={`mx-auto flex h-14 items-center justify-between gap-3 px-4 ${wide ? 'max-w-7xl' : 'max-w-5xl'}`}>
          <div className="flex min-w-0 items-center gap-3">
            <NavLink to="/" className="flex shrink-0 items-center gap-2" aria-label="FantasyHoops home">
              <span className="grid size-8 place-items-center rounded-lg bg-accent text-lg">🏀</span>
              <span className="hidden font-display text-2xl font-extrabold uppercase tracking-wide lg:inline">
                Fantasy<span className="text-accent">Hoops</span>
              </span>
            </NavLink>
            <LeagueSwitcher />
          </div>
          <div className="flex items-center gap-2">
          <nav className="hidden gap-1 md:flex">
            {NAV.map((n) => (
              <NavLink
                key={n.to}
                to={navTo(n.to)}
                end={n.to === '/'}
                title={grayed(n.to) ? 'Import a league first' : undefined}
                className={({ isActive }) =>
                  `rounded-lg px-3.5 py-2 text-sm font-semibold transition ${grayed(n.to) ? 'text-faint opacity-50' : isActive ? 'bg-accent-soft text-accent' : 'text-muted hover:text-ink'}`
                }
              >
                {n.label}
              </NavLink>
            ))}
          </nav>
          <ValueSourceSwitch />
          </div>
        </div>
        {switching && rankings && <div className="absolute inset-x-0 bottom-0 h-0.5 overflow-hidden"><div className="h-full w-1/3 animate-[slide_1s_ease-in-out_infinite] bg-accent" /></div>}
      </header>

      <main className={`mx-auto px-4 pt-6 ${wide ? 'max-w-7xl' : 'max-w-5xl'}`}>
        {rankings ? (
          <div className={`transition-opacity duration-200 ${switching ? 'pointer-events-none opacity-50' : ''}`}><Outlet /></div>
        ) : error ? (
          <ApiError message={error} />
        ) : (
          <LoadingState />
        )}
        {rankings && (
          <p className="mt-10 text-center text-xs text-faint">
            Projections updated {formatAsOf(rankings.data_as_of)}
            {loading && ' · refreshing…'}
            {error && <span className="text-down"> · couldn't refresh: {error}</span>}
          </p>
        )}
      </main>

      {/* Mobile tab bar */}
      <nav className="fixed inset-x-0 bottom-0 z-30 border-t border-line bg-panel/95 pb-[env(safe-area-inset-bottom)] backdrop-blur-lg md:hidden">
        <div className="grid grid-cols-4">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={navTo(n.to)}
              end={n.to === '/'}
              className={({ isActive }) => `flex flex-col items-center gap-1 py-2.5 text-[11px] font-semibold ${grayed(n.to) ? 'text-faint opacity-50' : isActive ? 'text-accent' : 'text-muted'}`}
            >
              <Icon d={n.icon} />
              {n.label}
            </NavLink>
          ))}
        </div>
      </nav>
    </div>
  )
}

function LoadingState() {
  return (
    <div className="space-y-3" aria-busy="true" aria-label="Loading rankings">
      <div className="h-9 w-64 animate-pulse rounded-lg bg-white/5" />
      <div className="h-4 w-80 animate-pulse rounded bg-white/5" />
      {Array.from({ length: 8 }, (_, i) => (
        <div key={i} className="h-14 animate-pulse rounded-2xl bg-white/[0.04]" />
      ))}
    </div>
  )
}

function ApiError({ message }: { message: string }) {
  return (
    <div className="mx-auto max-w-lg rounded-2xl border border-line bg-card p-6 text-center">
      <h1 className="font-display text-2xl font-bold uppercase">Can't load rankings</h1>
      <p className="mt-2 text-sm text-muted">{message}</p>
      <p className="mt-4 text-xs text-faint">The server may be offline. Try again in a few minutes.</p>
    </div>
  )
}
