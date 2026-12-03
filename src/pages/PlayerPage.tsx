import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { CAT_LABEL, VALUE_SOURCES, type Cat, type Ranked } from '../lib/values'
import { CAT_PRESETS, PTS_STATS } from '../lib/league'
import { useData, useRankings, useSettings } from '../lib/settings'
import { usePlayerTabs } from '../lib/playerTabs'
import { fetchPlayer, type PlayerDetail } from '../lib/api'
import { heatFromZ } from '../lib/colors'
import { Avatar, Card, Change, HeatLegend, InjuryTag, PosChip, PosChips } from '../components/ui'
import { FormatControls } from './Rankings'
import ValueBreakdown from '../components/ValueBreakdown'
import ValueChart from '../components/ValueChart'
import { useAdmin } from '../lib/admin'
import { setAvailabilityOverride } from '../lib/api'
import { fmtFp } from '../lib/format'
import { teamLogo } from '../lib/images'

const SECTIONS = [
  { id: 'overview', label: 'Overview' },
  { id: 'value', label: 'How the value works' },
  { id: 'profile', label: 'Categories' },
  { id: 'trend', label: 'Value trend' },
  { id: 'stats', label: 'Per game' },
  { id: 'fantasy', label: 'Fantasy points' },
  { id: 'games', label: 'Recent games' },
  { id: 'similar', label: 'Similar' },
] as const
type SectionId = (typeof SECTIONS)[number]['id']

// Header (56px) + the sticky tab bars below it.
const STICKY_OFFSET = 150

export default function PlayerPage() {
  const { id = '' } = useParams()
  const { format, league, valueSource } = useSettings()
  const all = useRankings()
  const { open } = usePlayerTabs()
  const r = all.find((x) => x.player.id === id)
  const exists = !!r
  const detail = usePlayerDetail(id)
  const { rankings } = useData()

  // Opening a player page opens (or focuses) its tab and starts at the top.
  useEffect(() => {
    if (exists) open(id)
    window.scrollTo({ top: 0 })
  }, [id, exists, open])

  if (!r) return <p className="py-20 text-center text-muted">Player not found. <Link to="/" className="text-accent">Back to rankings</Link></p>

  const p = r.player
  const color = p.teamColor ?? '#555'
  const profileCats = league.scoring === 'cats' ? league.cats : CAT_PRESETS[0].cats
  const idx = all.indexOf(r)
  const neighbors = all.slice(Math.max(0, idx - 3), idx + 4).filter((x) => x !== r)
  const sourceLabel = VALUE_SOURCES.find((s) => s.id === valueSource)?.label
  // The trend's points are the weekly history dates (oldest first) and then today; align from the end.
  const allDates = [...(rankings?.history_dates ?? []), rankings?.as_of_date ?? new Date().toISOString().slice(0, 10)]
  const trendDates = allDates.slice(-r.trend.length)

  // [label, value, category used for shading]
  const stats: [string, string | number, Cat | null][] = [
    ['PTS', p.pts, 'pts'], ['REB', p.reb, 'reb'], ['AST', p.ast, 'ast'], ['STL', p.stl, 'stl'], ['BLK', p.blk, 'blk'], ['3PM', p.tpm, 'tpm'],
    ['FG%', (p.fgp * 100).toFixed(1), 'fgp'], ['FT%', (p.ftp * 100).toFixed(1), 'ftp'], ['TO', p.tov, 'tov'],
    ['MIN', p.min, null], ['GP', p.gp, null], ['FP/G', fmtFp(r.fpts), null],
  ]

  return (
    <div>
      <div className="sticky top-14 z-20 -mx-4 -mt-6 border-b border-line/60 bg-bg/90 px-4 pt-3 backdrop-blur-lg">
        <PlayerTabStrip currentId={id} all={all} />
        <SectionNav points={league.scoring === 'points'} />
      </div>

      <div className="mt-4 space-y-4">
        <section id="overview" className="scroll-mt-40 space-y-4">
          <Card className="relative overflow-hidden p-5 sm:p-6">
            <div className="pointer-events-none absolute -top-24 -right-24 size-72 rounded-full opacity-30 blur-3xl" style={{ background: color }} />
            <div className="relative flex flex-col gap-5 sm:flex-row sm:items-center">
              <Avatar player={p} size={96} />
              <div className="flex-1">
                <div className="flex items-center gap-2">
                  <h1 className="font-display text-4xl font-bold uppercase leading-none">{p.name}</h1>
                  <InjuryTag player={p} long />
                </div>
                {p.injury === 'OUT' && (
                  <p className="mt-1 text-xs text-down/90">
                    {detail?.availability?.long_term === 'career'
                      ? 'Retired.'
                      : detail?.availability?.long_term === 'season'
                      ? 'Out for the season.'
                      : p.expectedReturn
                      ? `Out about ${p.gamesOut ?? 'several'} more game${p.gamesOut === 1 ? '' : 's'}.`
                      : 'No return date yet.'}
                    {detail?.availability?.note && <span className="mt-0.5 block text-faint">“{detail.availability.note}”</span>}
                  </p>
                )}
                <AdminStatus id={p.id} override={detail?.availability?.manual_override ?? null} />
                <div className="mt-2 flex items-center gap-2 text-sm text-muted">
                  <PosChips r={r} />
                  {teamLogo(p.team) && <img src={teamLogo(p.team)!} alt="" className="size-5" />}
                  {p.team}{p.age != null && ` · Age ${p.age}`}
                </div>
                <div className="mt-3 flex flex-wrap gap-2 text-xs font-semibold">
                  <span className="rounded-full bg-white/5 px-2.5 py-1">Overall #{r.rank}</span>
                  <span className="rounded-full bg-accent-soft px-2.5 py-1 text-accent">Tier {r.tier}</span>
                  <span className="num rounded-full bg-white/5 px-2.5 py-1"
                    title={`About ${r.expectedGames.toFixed(0)} expected`}>
                    {r.gamesLeft ?? r.expectedGames.toFixed(0)} games left
                  </span>
                  {league.scoring === 'points' && (
                    <span className="num rounded-full bg-white/5 px-2.5 py-1" title="Fantasy points per game">
                      {r.season ? `${fmtFp(r.season.fpts)} FP/G this season · ` : ''}proj {fmtFp(r.fpts)}
                    </span>
                  )}
                  <span className="num rounded-full bg-white/5 px-2.5 py-1" title="Value over a waiver-level player, per game">
                    VORP {r.vorpPerGame >= 0 ? '+' : ''}{r.vorpPerGame.toFixed(2)}/g
                  </span>
                </div>
              </div>
              <div className="sm:text-right">
                <div className="text-xs font-bold uppercase tracking-widest text-muted">{format} value</div>
                <a href="#value" onClick={(e) => { e.preventDefault(); document.getElementById('value')?.scrollIntoView({ behavior: 'smooth' }) }}
                  className="num block font-display text-6xl font-bold leading-none decoration-accent/50 decoration-dotted underline-offset-8 hover:underline"
                  title="How this is calculated">{r.value.toFixed(1)}</a>
                <Change value={r.change} className="text-sm" /> <span className="text-xs text-faint">30d · {sourceLabel}</span>
              </div>
            </div>
          </Card>
          <FormatControls />
        </section>

        <section id="value" className="scroll-mt-40">
          <ValueBreakdown playerId={p.id} />
        </section>

        <div className="grid gap-4 md:grid-cols-5">
          <section id="profile" className="scroll-mt-40 md:col-span-3">
            <Card className="h-full p-5">
              <div className="mb-4 flex items-baseline justify-between">
                <h2 className="font-display text-xl font-bold uppercase">Category profile</h2>
                <span className="text-xs text-faint">z-score vs. player pool</span>
              </div>
              <div className="space-y-2.5">
                {profileCats.map((c) => {
                  const z = Math.max(-3, Math.min(3, r.catZ[c]))
                  const pct = (Math.abs(z) / 3) * 50
                  return (
                    <div key={c} className="flex items-center gap-3">
                      <span className="w-9 text-xs font-bold text-muted">{CAT_LABEL[c]}</span>
                      <div className="relative h-2.5 flex-1 rounded-full bg-white/5">
                        <div className="absolute inset-y-0 left-1/2 w-px bg-line" />
                        <div
                          className={`absolute inset-y-0 rounded-full ${z >= 0 ? 'bg-up' : 'bg-down'}`}
                          style={z >= 0 ? { left: '50%', width: `${pct}%` } : { right: '50%', width: `${pct}%` }}
                        />
                      </div>
                      <span className={`num w-10 text-right text-xs font-semibold ${z >= 0 ? 'text-up' : 'text-down'}`}>
                        {z >= 0 ? '+' : ''}{r.catZ[c].toFixed(1)}
                      </span>
                    </div>
                  )
                })}
              </div>
            </Card>
          </section>

          <section id="trend" className="scroll-mt-40 md:col-span-2">
            <Card className="h-full p-5">
              <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
                <h2 className="font-display text-xl font-bold uppercase">Value trend</h2>
                {r.trend.length > 1 && (
                  <span className="num text-sm text-muted">
                    {r.trend[0].toFixed(1)} → <b className="text-ink">{r.trend[r.trend.length - 1].toFixed(1)}</b>{' '}
                    <Change value={r.trend[r.trend.length - 1] - r.trend[0]} className="ml-1" />
                    <span className="ml-1 text-xs text-faint">over {r.trend.length - 1} wk{r.trend.length > 2 ? 's' : ''}</span>
                  </span>
                )}
              </div>
              <ValueChart values={r.trend} dates={trendDates} />
                          </Card>
          </section>
        </div>

        <section id="stats" className="scroll-mt-40">
          <Card className="p-5">
            <div className="mb-4 flex items-baseline justify-between">
              <h2 className="font-display text-xl font-bold uppercase">Projected per game</h2>
              <span className="text-xs text-faint">rest of season</span>
            </div>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
              {stats.map(([k, v, c]) => (
                <div key={k} className={`rounded-xl px-3 py-2.5 ${c ? heatFromZ(r.catZ[c]) : 'bg-white/[0.03]'}`}>
                  <div className="text-[11px] font-bold opacity-80">{k}</div>
                  <div className="num font-display text-2xl font-bold">{v}</div>
                </div>
              ))}
            </div>
            {detail?.season && detail.season.gp > 0 && <SeasonLine s={detail.season} />}
            <HeatLegend className="mt-3" />
          </Card>
        </section>

        {league.scoring === 'points' && (
          <FantasyPoints seasonFp={r.season?.fpts ?? null} seasonGp={r.season?.gp ?? 0} projected={r.fpts} detail={detail} weights={league.weights} />
        )}

        <section id="games" className="scroll-mt-40">
          <RecentGames detail={detail} weights={league.scoring === 'points' ? league.weights : null} />
        </section>

        <section id="similar" className="scroll-mt-40">
          <Card className="p-5">
            <div className="mb-3 flex items-baseline justify-between">
              <h2 className="font-display text-xl font-bold uppercase">Similar value</h2>
              <Link to={`/trade?give=${p.id}`} className="text-sm font-semibold text-accent">Open in trade calculator →</Link>
            </div>
            <div className="divide-y divide-line/60">
              {neighbors.map((n) => (
                <Link key={n.player.id} to={`/player/${n.player.id}`} className="flex items-center gap-3 py-2.5">
                  <span className="num w-6 text-center font-display font-bold text-faint">{n.rank}</span>
                  <Avatar player={n.player} size={32} />
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold">{n.player.name}</span>
                  <PosChips r={n} />
                  <span className="num w-12 text-right font-display text-lg font-bold">{n.value.toFixed(1)}</span>
                </Link>
              ))}
            </div>
          </Card>
        </section>
      </div>
    </div>
  )
}

function usePlayerDetail(id: string): PlayerDetail | null {
  const [state, setState] = useState<{ id: string; data: PlayerDetail } | null>(null)
  useEffect(() => {
    const ctl = new AbortController()
    fetchPlayer(id, ctl.signal)
      .then((data) => setState({ id, data }))
      .catch(() => { /* the section shows its own empty state */ })
    return () => ctl.abort()
  }, [id])
  return state?.id === id ? state.data : null
}

function SeasonLine({ s }: { s: PlayerDetail['season'] }) {
  const pct = (v: number | null) => (v == null ? '—' : (v * 100).toFixed(1))
  const items: [string, string | number][] = [
    ['PTS', s.pts], ['REB', s.reb], ['AST', s.ast], ['STL', s.stl], ['BLK', s.blk], ['3PM', s.tpm],
    ['FG%', pct(s.fgp)], ['FT%', pct(s.ftp)], ['TO', s.tov], ['MIN', s.min],
  ]
  return (
    <div className="mt-3 rounded-xl bg-white/[0.03] px-3 py-2.5">
      <div className="mb-1 text-[11px] font-bold uppercase tracking-widest text-faint">This season so far · {s.gp} games</div>
      <div className="num flex flex-wrap gap-x-4 gap-y-1 text-sm">
        {items.map(([k, v]) => (
          <span key={k}><span className="text-xs font-bold text-muted">{k}</span> {v}</span>
        ))}
      </div>
    </div>
  )
}

type GameRow = PlayerDetail['recent_games'][number]

/** Fantasy points for one game under the League-page point values. */
function gameFp(g: GameRow, w: Record<string, number>): number {
  const line = g as unknown as Record<string, number>
  const tens = (['pts', 'reb', 'ast', 'stl', 'blk'] as const).filter((k) => (line[k] ?? 0) >= 10).length
  const bonus: Record<string, number> = { dd: +(tens >= 2), td: +(tens >= 3), pts40: +((line.pts ?? 0) >= 40), pts50: +((line.pts ?? 0) >= 50),
    reb20: +((line.reb ?? 0) >= 20), ast15: +((line.ast ?? 0) >= 15) }
  return PTS_STATS.reduce((sum, k) => sum + (w[k] ?? 0) * (bonus[k] ?? line[k] ?? 0), 0)
}

function FantasyPoints({ seasonFp, seasonGp, projected, detail, weights }: {
  seasonFp: number | null; seasonGp: number; projected: number; detail: PlayerDetail | null; weights: Record<string, number>
}) {
  const played = (detail?.recent_games ?? []).filter((g) => !g.dnp)
  const fps = played.map((g) => gameFp(g, weights))
  const recent = fps.length ? fps.reduce((a, b) => a + b, 0) / fps.length : null
  const best = fps.length ? Math.max(...fps) : null
  const worst = fps.length ? Math.min(...fps) : null
  const tiles: [string, string, string][] = [
    ['This season', seasonFp != null ? fmtFp(seasonFp) : '—', seasonGp ? `${seasonGp} games` : 'no games yet'],
    [`Last ${fps.length || 10}`, recent != null ? fmtFp(recent) : '—', best != null ? `high ${fmtFp(best)} · low ${fmtFp(worst!)}` : ''],
    ['Projected', fmtFp(projected), 'rest of season, per game'],
  ]
  return (
    <section id="fantasy" className="scroll-mt-40">
      <Card className="p-5">
        <div className="mb-4 flex items-baseline justify-between">
          <h2 className="font-display text-xl font-bold uppercase">Fantasy points</h2>
          <span className="text-xs text-faint">per game</span>
        </div>
        <div className="grid grid-cols-3 gap-2">
          {tiles.map(([label, v, sub]) => (
            <div key={label} className={`rounded-xl px-3 py-2.5 ${label === 'Projected' ? 'bg-accent-soft' : 'bg-white/[0.03]'}`}>
              <div className="text-[11px] font-bold uppercase tracking-widest opacity-80">{label}</div>
              <div className="num font-display text-3xl font-bold">{v}</div>
              <div className="num text-xs text-faint">{sub}</div>
            </div>
          ))}
        </div>
      </Card>
    </section>
  )
}

function RecentGames({ detail, weights }: { detail: PlayerDetail | null; weights: Record<string, number> | null }) {
  const games = detail?.recent_games ?? []
  return (
    <Card className="overflow-hidden">
      <div className="flex items-baseline justify-between p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Recent games</h2>
        <span className="text-xs text-faint">last {games.length || 10}</span>
      </div>
      {!detail ? (
        <div className="space-y-2 p-4 pt-1">{[0, 1, 2].map((i) => <div key={i} className="h-7 animate-pulse rounded bg-white/5" />)}</div>
      ) : games.length === 0 ? (
        <p className="px-4 pb-5 text-sm text-muted">No games this season yet.</p>
      ) : (
        <div className="hscroll">
          <table className="num w-full min-w-[560px] text-sm">
            <thead>
              <tr className="text-xs text-muted">
                {['Date', 'Opp', ...(weights ? ['FP'] : []), 'MIN', 'PTS', 'REB', 'AST', 'STL', 'BLK', '3PM', 'TO', 'FG', 'FT'].map((h, i) => (
                  <th key={h} className={`py-2 font-semibold ${i < 2 ? 'px-4 text-left' : 'px-2 text-right'}`}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {games.map((g) => (
                <tr key={g.date} className="border-t border-line/60">
                  <td className="px-4 py-2 text-muted">{new Date(`${g.date}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</td>
                  <td className="px-4 py-2 font-semibold">{g.home ? 'vs' : '@'} {g.opp}</td>
                  {g.dnp ? (
                    <td colSpan={weights ? 11 : 10} className="px-2 py-2 text-right text-xs text-faint">Did not play</td>
                  ) : (
                    <>
                      {weights && <td className="px-2 py-2 text-right font-display text-base font-bold text-accent">{fmtFp(gameFp(g, weights))}</td>}
                      {[g.min, g.pts, g.reb, g.ast, g.stl, g.blk, g.tpm, g.tov].map((v, i) => (
                        <td key={i} className={`px-2 py-2 text-right ${i === 1 ? 'font-semibold' : ''}`}>{v}</td>
                      ))}
                      <td className="px-2 py-2 text-right text-muted">{g.fgm}-{g.fga}</td>
                      <td className="px-2 py-2 text-right text-muted">{g.ftm}-{g.fta}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

/** Open players as tabs: click to switch, ✕ to close, + to open another. */
function PlayerTabStrip({ currentId, all }: { currentId: string; all: Ranked[] }) {
  const { tabs, close } = usePlayerTabs()
  const nav = useNavigate()
  const byId = new Map(all.map((r) => [r.player.id, r]))
  const open = tabs.map((t) => byId.get(t)).filter((x): x is Ranked => !!x)

  const onClose = (id: string) => {
    if (id === currentId) {
      const i = tabs.indexOf(id)
      const next = tabs[i + 1] ?? tabs[i - 1]
      nav(next ? `/player/${next}` : '/')
    }
    close(id)
  }

  return (
    <div role="tablist" aria-label="Open players" className="flex flex-wrap items-center gap-1.5 pb-2">
      {open.map((r) => {
        const on = r.player.id === currentId
        return (
          <div
            key={r.player.id}
            className={`group flex shrink-0 items-center rounded-xl border transition ${on ? 'border-accent bg-accent-soft' : 'border-line bg-panel hover:border-muted'}`}
          >
            <button
              role="tab"
              aria-selected={on}
              onClick={() => nav(`/player/${r.player.id}`)}
              className="flex items-center gap-2 py-1 pr-1 pl-1.5"
            >
              <Avatar player={r.player} size={24} />
              <span className={`max-w-28 truncate text-sm font-semibold ${on ? 'text-accent' : 'hidden sm:inline'}`}>{shortName(r.player.name)}</span>
              <span className={on ? '' : 'hidden sm:inline'}><PosChip pos={r.player.pos[0]} /></span>
            </button>
            <button
              onClick={() => onClose(r.player.id)}
              aria-label={`Close ${r.player.name}`}
              className={`mr-1 size-6 place-items-center rounded-full text-xs text-muted hover:bg-white/10 hover:text-ink ${on ? 'grid' : 'hidden sm:grid'}`}
            >
              ✕
            </button>
          </div>
        )
      })}
      <AddTab all={all} exclude={new Set(tabs)} />
    </div>
  )
}

const shortName = (n: string) => {
  const [first, ...rest] = n.split(' ')
  return rest.length ? `${first[0]}. ${rest.join(' ')}` : n
}

function AddTab({ all, exclude }: { all: Ranked[]; exclude: Set<string> }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const nav = useNavigate()
  const ref = useRef<HTMLDivElement>(null)
  const results = all.filter((r) => !exclude.has(r.player.id) && r.player.name.toLowerCase().includes(q.trim().toLowerCase())).slice(0, 6)

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => !ref.current?.contains(e.target as Node) && setOpen(false)
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={ref} className="shrink-0">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-label="Open another player"
        aria-expanded={open}
        className="grid size-9 place-items-center rounded-xl border border-dashed border-line text-lg text-muted hover:border-accent hover:text-accent"
      >
        +
      </button>
      {open && (
        // Fixed so the strip's horizontal scroll doesn't clip it
        <div className="fixed inset-x-4 top-28 z-40 mx-auto max-w-sm overflow-hidden rounded-2xl border border-line bg-panel p-2 shadow-2xl">
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Open a player…"
            className="w-full rounded-xl border border-line bg-bg px-3 py-2 text-sm placeholder:text-faint focus:border-accent focus:outline-none"
          />
          <div className="mt-1">
            {results.map((r) => (
              <button
                key={r.player.id}
                onClick={() => {
                  setOpen(false)
                  setQ('')
                  nav(`/player/${r.player.id}`)
                }}
                className="flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left hover:bg-white/5"
              >
                <Avatar player={r.player} size={26} />
                <span className="min-w-0 flex-1 truncate text-sm font-semibold">{r.player.name}</span>
                <PosChips r={r} />
                <span className="num w-10 text-right text-sm text-muted">{r.value.toFixed(1)}</span>
              </button>
            ))}
            {results.length === 0 && <p className="px-2 py-3 text-sm text-faint">No players match.</p>}
          </div>
        </div>
      )}
    </div>
  )
}

/** Section tabs that jump down the page and highlight whichever section you're reading. */
function SectionNav({ points }: { points: boolean }) {
  const sections = SECTIONS.filter((s) => points || s.id !== 'fantasy')
  const [active, setActive] = useState<SectionId>('overview')
  // After a click, keep the clicked tab lit while the smooth scroll runs (a short page may not be able to
  // scroll that section all the way to the top, which would otherwise light a different tab).
  const lockUntil = useRef(0)

  useEffect(() => {
    let frame = 0
    const update = () => {
      frame = 0
      if (Date.now() < lockUntil.current) return
      // At the very bottom, the last section wins even if it's too short to reach the top.
      if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) {
        setActive(SECTIONS[SECTIONS.length - 1].id)
        return
      }
      let current: SectionId = SECTIONS[0].id
      for (const s of SECTIONS) {
        const el = document.getElementById(s.id)
        if (el && el.getBoundingClientRect().top <= STICKY_OFFSET + 8) current = s.id
      }
      setActive(current)
    }
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(update)
    }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      if (frame) cancelAnimationFrame(frame)
    }
  }, [])

  const jump = (id: SectionId) => {
    setActive(id)
    lockUntil.current = Date.now() + 900
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <>
    {/* Phones: one compact menu instead of a row of tabs */}
    <label className="mb-2 flex items-center gap-2 sm:hidden">
      <span className="text-xs font-semibold text-muted">Jump to</span>
      <select value={active} onChange={(e) => jump(e.target.value as SectionId)}
        className="flex-1 rounded-lg border border-line bg-panel px-2.5 py-1.5 text-sm font-semibold text-ink">
        {sections.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
      </select>
    </label>
    <nav aria-label="Sections" className="hidden gap-1 sm:flex sm:flex-wrap">
      {sections.map((s) => {
        const on = s.id === active
        return (
          <button
            key={s.id}
            onClick={() => jump(s.id)}
            aria-current={on ? 'true' : undefined}
            className={`shrink-0 border-b-2 px-3 py-2 text-sm font-semibold transition ${on ? 'border-accent text-accent' : 'border-transparent text-muted hover:text-ink'}`}
          >
            {s.label}
          </button>
        )
      })}
    </nav>
    </>
  )
}

/** Admin only (D64): set a player out for the season or retired, or clear it. Values update within a minute. */
function AdminStatus({ id, override }: { id: string; override: string | null }) {
  const { admin } = useAdmin()
  const [cur, setCur] = useState<string | null>(override)
  const [msg, setMsg] = useState<string | null>(null)
  useEffect(() => setCur(override), [override])
  if (!admin) return null
  const set = async (status: 'season' | 'retired' | null) => {
    setMsg(null)
    try {
      await setAvailabilityOverride(id, status)
      setCur(status)
      setMsg(status ? 'Saved. Values update within a minute.' : 'Cleared. Values update within a minute.')
    } catch (e) { setMsg((e as Error).message) }
  }
  const btn = 'rounded-lg px-2.5 py-1 text-xs font-semibold disabled:opacity-40'
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
      <span className="font-bold uppercase tracking-widest text-faint">Admin</span>
      <button className={`${btn} bg-down/15 text-down hover:bg-down/25`} disabled={cur === 'season'} onClick={() => set('season')}>Mark out for season</button>
      <button className={`${btn} bg-white/5 hover:bg-white/10`} disabled={cur === 'retired'} onClick={() => set('retired')}>Mark retired</button>
      {cur && <button className={`${btn} bg-white/5 hover:bg-white/10`} onClick={() => set(null)}>Clear ({cur === 'season' ? 'out for season' : cur})</button>}
      {msg && <span className="text-muted">{msg}</span>}
    </div>
  )
}
