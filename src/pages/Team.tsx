import { Fragment, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { CAT_LABEL, type Cat, type Ranked } from '../lib/values'
import { LOWER_IS_BETTER } from '../lib/league'
import { useData, useRankings, useSettings } from '../lib/settings'
import { fmtCat } from '../lib/leagueData'
import { heatFromPct, heatFromRank } from '../lib/colors'
import {
  errorMessage, fetchActivity, fetchLiveMatchups, fetchPowerRankings, fetchTeamStrength, fetchWaivers, formatAsOf, resyncLeague, scoringQuery,
  type ActivityItem, type Waivers, type WaiverRow, type LeagueDetail, type LiveMatchups, type PowerRankings,
  type Record3, type TeamStrength,
} from '../lib/api'
import { Avatar, Card, HeatLegend, InjuryTag, PosChips, SectionTitle, Segmented } from '../components/ui'
import PlayerCard from '../components/PlayerCard'
import { fmtFp, fmtFpSigned } from '../lib/format'

/** Fetch something derived from the league; refetches when the league, team or underlying data changes. */
function useLeagueFetch<T>(key: string | null, load: (signal: AbortSignal) => Promise<T>): { data: T | null; error: string | null } {
  const [state, setState] = useState<{ key: string; data: T | null; error: string | null } | null>(null)
  useEffect(() => {
    if (!key) return
    const ctl = new AbortController()
    load(ctl.signal)
      .then((data) => setState({ key, data, error: null }))
      .catch((e: Error) => {
        if (e.name !== 'AbortError') setState({ key, data: null, error: e.message })
      })
    return () => ctl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return state?.key === key ? { data: state.data, error: state.error } : { data: null, error: null }
}

const ordinal = (n: number) => `${n}${['th', 'st', 'nd', 'rd'][(n % 100 >= 11 && n % 100 <= 13) || n % 10 > 3 ? 0 : n % 10]}`
const oddsText = (p: number) => (p > 0.995 ? '>99%' : p < 0.005 ? '<1%' : pct(p))
const rec = (r: Record3 | null | undefined) => (r ? `${r.w}-${r.l}${r.t ? `-${r.t}` : ''}` : '—')
const pct = (x: number | null | undefined, digits = 0) => (x == null ? '—' : `${(x * 100).toFixed(digits)}%`)
const shortDate = (iso: string, opts: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric' }) =>
  new Date(`${iso}T12:00`).toLocaleDateString(undefined, opts)

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'matchup', label: 'Matchup' },
  { id: 'waivers', label: 'Waivers' },
  { id: 'standings', label: 'Standings' },
  { id: 'activity', label: 'League activity' },
  { id: 'roster', label: 'Roster' },
] as const
type Tab = (typeof TABS)[number]['id']

export default function Team() {
  const { leagueDetail, leagues, leagueVersion } = useData()
  const { leagueId, myTeamId, league } = useSettings()
  const [params, setParams] = useSearchParams()
  const tab: Tab = (TABS.find((t) => t.id === params.get('tab'))?.id) ?? 'overview'
  const go = (t: Tab) => setParams(t === 'overview' ? {} : { tab: t }, { replace: true })
  const [card, setCard] = useState<string | null>(null)
  const all = useRankings()
  const byId = useMemo(() => new Map(all.map((r) => [r.player.id, r])), [all])

  const sq = scoringQuery(league) // the sample league follows your League-page scoring
  const power = useLeagueFetch(leagueId ? `${leagueId}:${leagueVersion}:${sq}` : null, (sig) => fetchPowerRankings(leagueId!, sq, sig))
  const strength = useLeagueFetch(leagueId && myTeamId ? `${leagueId}:${myTeamId}:${leagueVersion}:${sq}` : null, (sig) =>
    fetchTeamStrength(leagueId!, myTeamId!, sq, sig),
  )
  // Waivers take a second or two: load them in the background so the tab (and the overview alert) are ready.
  const waivers = useLeagueFetch(leagueId && myTeamId ? `w:${leagueId}:${myTeamId}:${leagueVersion}:${sq}` : null, (sig) =>
    fetchWaivers(leagueId!, myTeamId!, sq, sig),
  )

  if (leagues && leagues.length === 0) {
    return (
      <div className="py-20 text-center text-muted">
        No leagues yet. <Link to="/league" className="text-accent">Connect your ESPN league</Link>, or create the sample league with <code className="rounded bg-white/5 px-1.5 py-0.5">python -m fh.cli sample-league</code>.
      </div>
    )
  }
  if (!leagueDetail || !myTeamId) return <p className="py-20 text-center text-muted">Loading league…</p>
  const open = (id: string) => setCard(id)
  const cardR = card ? byId.get(card) : undefined

  return (
    <div className="space-y-4">
      <LeagueHeader detail={leagueDetail} />
      <nav aria-label="My Team sections" className="sticky top-14 z-20 -mx-4 border-b border-line/60 bg-bg/90 px-4 backdrop-blur-lg">
        <div role="tablist" className="scrollbar-none flex gap-1 overflow-x-auto">
          {TABS.map((t) => {
            const on = t.id === tab
            const badge = t.id === 'waivers' && waivers.data ? waivers.data.drops.length : 0
            return (
              <button key={t.id} role="tab" aria-selected={on} onClick={() => go(t.id)}
                className={`flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2.5 text-sm font-semibold transition ${on ? 'border-accent text-accent' : 'border-transparent text-muted hover:text-ink'}`}>
                {t.label}
                {badge > 0 && <span className="grid size-4 place-items-center rounded-full bg-gold text-[10px] font-bold text-black" title="Drop suggestions">{badge}</span>}
              </button>
            )
          })}
        </div>
      </nav>
      {strength.error && <p className="rounded-xl bg-down/10 p-3 text-sm text-down">Couldn't load your team: {strength.error}</p>}

      {tab === 'overview' && (
        <>
          <TopTiles strength={strength.data} power={power.data} myTeamId={myTeamId} />
          <LiveCard leagueId={leagueId!} myTeamId={myTeamId} sq={sq} />
          <WaiverAlert w={waivers.data} loading={!waivers.data && !waivers.error} byId={byId} onOpen={open} onMore={() => go('waivers')} />
          {power.data && <StandingsCard p={power.data} myTeamId={myTeamId} compact onMore={() => go('standings')} />}
        </>
      )}
      {tab === 'matchup' && (
        strength.data ? (
          <>
            <ThisWeek s={strength.data} detail={leagueDetail} />
            <LeagueGrid s={strength.data} detail={leagueDetail} myTeamId={myTeamId} />
          </>
        ) : <Loading />
      )}
      {tab === 'waivers' && <WaiversTab w={waivers.data} error={waivers.error} byId={byId} onOpen={open} />}
      {tab === 'standings' && (
        power.data ? (
          <>
            <StandingsCard p={power.data} myTeamId={myTeamId} />
            <PowerTable p={power.data} myTeamId={myTeamId} />
            <HowCalculated p={power.data} />
          </>
        ) : <Loading />
      )}
      {tab === 'activity' && <ActivityTab leagueId={leagueId!} detail={leagueDetail} myTeamId={myTeamId} byId={byId} onOpen={open} />}
      {tab === 'roster' && <RosterCard detail={leagueDetail} myTeamId={myTeamId} strength={strength.data} onOpen={open} />}
      {cardR && <PlayerCard r={cardR} onClose={() => setCard(null)} />}
    </div>
  )
}

const Loading = () => <Card className="p-8 text-center text-sm text-muted" aria-busy="true">Loading…</Card>

function LeagueHeader({ detail }: { detail: LeagueDetail }) {
  const { leagues } = useData()
  const { leagueId, setLeagueId, myTeamId, setMyTeamId, reloadLeague } = useSettings()
  const [sync, setSync] = useState<{ busy: boolean; msg: string | null }>({ busy: false, msg: null })
  const st = detail.settings
  const src = detail.source
  const scoring =
    detail.scoring_type === 'points' ? 'H2H points'
    : detail.scoring_type === 'roto' ? 'Rotisserie'
    : `H2H ${detail.matchup_format === 'each_category' ? 'each category' : 'most categories'} · ${st.categories.length}-cat`
  return (
    <div>
      <SectionTitle
        sub={
          <>
            {src && <span className="mr-1.5 rounded bg-[#d00] px-1.5 py-0.5 text-[10px] font-bold text-white">ESPN</span>}
            {scoring} · {detail.num_teams} teams · {st.playoff_teams} make the playoffs
            {detail.current_week != null && ` · Week ${detail.current_week} of ${st.regular_season_weeks}`}
            {detail.is_sample && (
              <span className="mt-1 block text-xs text-faint">
                Sample league: scored with your League Settings ({detail.scoring_type === 'points' ? 'points' : `${st.categories.length} categories`}). <Link to="/league" className="text-accent">Connect your ESPN league</Link> to see your own.
              </span>
            )}
          </>
        }
      >
        {detail.name}
      </SectionTitle>
      <div className="flex flex-wrap items-center gap-2">
        {leagues && leagues.length > 1 && (
          <Select label="League" value={leagueId ?? ''} onChange={(v) => setLeagueId(Number(v))}
            options={leagues.map((l) => ({ value: l.league_id, label: l.name }))} />
        )}
        <Select label="Your team" value={myTeamId ?? ''} onChange={(v) => setMyTeamId(Number(v))}
          options={detail.teams.map((t) => ({ value: t.team_id, label: t.name }))} />
        {src && (
          <span className="flex items-center gap-2 text-xs text-faint">
            Synced {formatAsOf(src.synced_at)}
            <button disabled={sync.busy}
              onClick={async () => {
                setSync({ busy: true, msg: null })
                try {
                  await resyncLeague(detail.league_id)
                  setSync({ busy: false, msg: 'Up to date' })
                  reloadLeague()
                } catch (e) {
                  setSync({ busy: false, msg: errorMessage(e) })
                }
              }}
              className="rounded-lg border border-line px-2 py-1 font-semibold text-muted hover:text-ink disabled:opacity-50">
              {sync.busy ? 'Syncing…' : 'Sync now'}
            </button>
            {sync.msg && <span>{sync.msg}</span>}
          </span>
        )}
      </div>
    </div>
  )
}

function Select({ label, value, onChange, options }: {
  label: string; value: string | number; onChange: (v: string) => void; options: { value: number | string; label: string }[]
}) {
  return (
    <label className="inline-flex items-center gap-2 rounded-xl border border-line bg-panel px-3 py-1.5 text-sm">
      <span className="text-[10px] font-bold uppercase tracking-widest text-muted">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} className="bg-transparent font-semibold focus:outline-none">
        {options.map((o) => <option key={o.value} value={o.value} className="bg-panel">{o.label}</option>)}
      </select>
    </label>
  )
}

function TopTiles({ strength, power, myTeamId }: { strength: TeamStrength | null; power: PowerRankings | null; myTeamId: number }) {
  const me = power?.teams.find((t) => t.team_id === myTeamId)
  const opp = strength?.opponent
  const cats = strength ? Object.keys(strength.projection.ranks).length : 0
  const isPoints = power?.scoring_type === 'points'
  const table = power ? standings(power).rows : []
  const placeIdx = table.findIndex((r) => r.team_id === myTeamId)
  const place = placeIdx >= 0 ? table[placeIdx] : null
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <Tile label="Record" value={place ? `${place.w}-${place.l}${place.t ? `-${place.t}` : ''}` : rec(me?.record)}
        sub={place ? `${ordinal(placeIdx + 1)} of ${power!.teams.length}${me ? ` · all-play ${rec(me.all_play)}` : ''}` : ''} />
      <Tile label="Power rank" value={me ? `#${me.power_rank}` : '—'} sub={power ? `of ${power.teams.length}` : ''} />
      <Tile label="Playoff odds" value={me?.playoff_pct == null ? '—' : oddsText(me.playoff_pct)} sub={me?.exp_seed ? `Projected seed ${me.exp_seed.toFixed(1)}` : ''}
        tone={me?.playoff_pct == null ? undefined : me.playoff_pct >= 0.5 ? 'up' : 'down'} />
      <Tile
        label={opp ? `This week vs ${opp.name}` : 'This week'}
        value={opp ? (isPoints ? oddsText(opp.p_win) : `${opp.exp_cat_wins.toFixed(1)}–${(cats - opp.exp_cat_wins).toFixed(1)}`) : '—'}
        sub={opp ? (isPoints ? 'chance to win the week' : `expected cats · ${pct(opp.p_win)} to win more`) : 'No matchup'}
        tone={opp ? (opp.p_win >= 0.5 ? 'up' : 'down') : undefined}
      />
    </div>
  )
}

function Tile({ label, value, sub, tone }: { label: string; value: string; sub: string; tone?: 'up' | 'down' }) {
  return (
    <Card className="p-4">
      <div className="truncate text-xs font-bold uppercase tracking-widest text-muted">{label}</div>
      <div className={`num mt-1 font-display text-3xl font-bold ${tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : ''}`}>{value}</div>
      <div className="truncate text-xs text-faint">{sub}</div>
    </Card>
  )
}

const statLabel = (k: string) => (k === 'fpts' ? 'Fantasy pts' : CAT_LABEL[k as Cat])
const statFmt = (k: string, v: number) => (k === 'fpts' ? fmtFp(v) : fmtCat(k as Cat, v))

function ThisWeek({ s, detail }: { s: TeamStrength; detail: LeagueDetail }) {
  const opp = s.opponent
  const keys = Object.keys(s.projection.ranks)
  const oppWeek = opp ? s.league_week[String(opp.team_id)] : null
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Week {s.week.number} matchup</h2>
        <span className="text-xs text-faint">
          {shortDate(s.week.start)} – {shortDate(s.week.end)}
          {s.week.days_played > 0 ? ` · ${s.week.days_played} day${s.week.days_played > 1 ? 's' : ''} played, rest projected` : ' · projected'}
          {' · '}{s.projection.games.toFixed(1)} starts
        </span>
      </div>
      {!opp || !oppWeek ? (
        <p className="px-4 pb-5 text-sm text-muted">No matchup this week.</p>
      ) : (
        <div className="scrollbar-none overflow-x-auto">
          <table className="num w-full min-w-[480px] text-sm">
            <thead>
              <tr className="text-xs text-muted">
                <th className="px-4 py-2 text-left font-semibold">{detail.scoring_type === 'points' ? '' : 'Category'}</th>
                <th className="px-2 py-2 text-right font-semibold">You</th>
                <th className="px-2 py-2 text-right font-semibold">{opp.name}</th>
                <th className="w-1/3 px-4 py-2 text-left font-semibold">Chance you win it</th>
              </tr>
            </thead>
            <tbody>
              {keys.map((k) => {
                const p = opp.cat_probs[k] ?? 0.5
                return (
                  <tr key={k} className="border-t border-line/60">
                    <td className="px-4 py-2 font-semibold">{statLabel(k)}</td>
                    <td className={`px-2 py-2 text-right ${p >= 0.5 ? 'font-semibold text-ink' : 'text-muted'}`}>{statFmt(k, s.projection.mean[k])}</td>
                    <td className={`px-2 py-2 text-right ${p < 0.5 ? 'font-semibold text-ink' : 'text-muted'}`}>{statFmt(k, oppWeek[k])}</td>
                    <td className="px-4 py-1.5">
                      <div className="flex items-center gap-2">
                        <div className="relative h-2 flex-1 overflow-hidden rounded-full bg-white/5" role="img" aria-label={`${pct(p)} chance`}>
                          <div className={`absolute inset-y-0 left-0 rounded-full ${p >= 0.5 ? 'bg-up/70' : 'bg-down/70'}`} style={{ width: `${p * 100}%` }} />
                        </div>
                        <span className={`w-10 text-right text-xs font-semibold ${p >= 0.5 ? 'text-up' : 'text-down'}`}>{pct(p)}</span>
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

function PowerTable({ p, myTeamId }: { p: PowerRankings; myTeamId: number }) {
  const cats = p.scoring_type !== 'points' && p.matchup_format === 'each_category'
  const [openRow, setOpenRow] = useState<number | null>(null)
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Power rankings</h2>
        <span className="text-xs text-faint">
          Blend: record {pct(p.weights.record)} · all-play {pct(p.weights.all_play)} · projected {pct(p.weights.projected)}
          {' · '}playoff odds from {p.sims.toLocaleString()} simulated seasons · tap a team for its breakdown
        </span>
      </div>
      <div className="scrollbar-none overflow-x-auto">
        <table className="num w-full min-w-[640px] text-sm">
          <thead>
            <tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold">#</th>
              <th className="px-2 py-2 text-left font-semibold">Team</th>
              <th className="px-2 py-2 text-right font-semibold">Record</th>
              <th className="px-2 py-2 text-right font-semibold" title="Record if you'd played every team every week">All-play</th>
              <th className="px-2 py-2 text-right font-semibold" title="Projected matchups won against the rest of the league, rest of season">
                {cats ? 'Proj. cats/wk' : 'Proj. win %'}
              </th>
              <th className="px-2 py-2 text-right font-semibold">Playoffs</th>
              <th className="px-4 py-2 text-right font-semibold">Seed</th>
            </tr>
          </thead>
          <tbody>
            {p.teams.map((t) => {
              const me = t.team_id === myTeamId
              const parts = t.parts
              return (
                <Fragment key={t.team_id}>
                <tr onClick={() => setOpenRow(openRow === t.team_id ? null : t.team_id)} aria-expanded={openRow === t.team_id}
                  className={`cursor-pointer border-t border-line/60 hover:bg-white/[0.02] ${me ? 'bg-accent-soft' : ''}`}>
                  <td className="px-4 py-2 font-display text-lg font-bold text-faint">{t.power_rank}</td>
                  <td className={`px-2 py-2 font-semibold whitespace-nowrap ${me ? 'text-accent' : ''}`}>{t.name}</td>
                  <td className="px-2 py-2 text-right">{rec(t.record)}</td>
                  <td className="px-2 py-2 text-right text-muted">{rec(t.all_play)}</td>
                  <td className="px-2 py-1.5 text-right">
                    <span className={`inline-block min-w-12 rounded-md px-1.5 py-1 text-xs font-semibold ${heatFromPct(t.projected_strength)}`}>
                      {cats ? t.exp_cat_wins.toFixed(1) : pct(t.projected_strength)}
                    </span>
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    {t.playoff_pct == null ? '—' : (
                      <span className={`inline-block min-w-14 rounded-md px-1.5 py-1 text-xs font-semibold ${heatFromPct(t.playoff_pct)}`}>
                        {t.playoff_pct > 0.995 ? '>99%' : t.playoff_pct < 0.005 ? '<1%' : pct(t.playoff_pct)}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-2 text-right text-muted">{t.exp_seed?.toFixed(1) ?? '—'}</td>
                </tr>
                {openRow === t.team_id && parts && (
                  <tr className="bg-white/[0.02]">
                    <td />
                    <td colSpan={6} className="px-2 pb-3 pt-1 text-xs text-muted">
                      <div className="num flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span>Power {(t.power_score * 100).toFixed(1)} =</span>
                        <span className="rounded bg-white/5 px-1.5 py-0.5">record {pct(parts.record_pct)} × {pct(p.weights.record)}</span>+
                        <span className="rounded bg-white/5 px-1.5 py-0.5">all-play {pct(parts.all_play_pct)} × {pct(p.weights.all_play)}</span>+
                        <span className="rounded bg-white/5 px-1.5 py-0.5">projected {pct(parts.projected)} × {pct(p.weights.projected)}</span>
                      </div>
                    </td>
                  </tr>
                )}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
      <HeatLegend />
    </Card>
  )
}

function LeagueGrid({ s, detail, myTeamId }: { s: TeamStrength; detail: LeagueDetail; myTeamId: number }) {
  const keys = Object.keys(s.projection.ranks)
  const teams = detail.teams
  const n = teams.length
  const val = (tid: number, k: string) => s.league_week[String(tid)]?.[k] ?? 0
  const rankOf = (tid: number, k: string) => {
    const v = val(tid, k)
    const lower = LOWER_IS_BETTER.includes(k as Cat)
    return teams.filter((t) => (lower ? val(t.team_id, k) < v : val(t.team_id, k) > v)).length + 1
  }
  return (
    <Card className="overflow-hidden">
      <div className="flex items-baseline justify-between p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Week {s.week.number} across the league</h2>
        <span className="text-xs text-faint">projected weekly totals · shaded by rank 1–{n}</span>
      </div>
      <div className="scrollbar-none overflow-x-auto">
        <table className="num w-full min-w-[640px] text-sm">
          <thead>
            <tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold">Team</th>
              {keys.map((k) => <th key={k} className="px-1 py-2 font-semibold">{k === 'fpts' ? 'FPTS' : CAT_LABEL[k as Cat]}</th>)}
            </tr>
          </thead>
          <tbody>
            {teams.map((t) => (
              <tr key={t.team_id} className={`border-t border-line/60 ${t.team_id === myTeamId ? 'bg-accent-soft' : ''}`}>
                <td className={`px-4 py-2 font-semibold whitespace-nowrap ${t.team_id === myTeamId ? 'text-accent' : ''}`}>{t.name}</td>
                {keys.map((k) => (
                  <td key={k} className="px-1 py-1.5 text-center">
                    <span className={`inline-block min-w-12 rounded-md px-1.5 py-1 text-xs font-semibold ${heatFromRank(rankOf(t.team_id, k), n)}`}>
                      {statFmt(k, val(t.team_id, k))}
                    </span>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <HeatLegend />
    </Card>
  )
}

function RosterCard({ detail, myTeamId, strength, onOpen }: { detail: LeagueDetail; myTeamId: number; strength: TeamStrength | null; onOpen: (id: string) => void }) {
  const all = useRankings()
  const byId = new Map(all.map((r) => [r.player.id, r]))
  const team = detail.teams.find((t) => t.team_id === myTeamId)
  const slots = strength?.lineup.slots ?? {}
  const starts = strength?.lineup.expected_starts ?? {}
  const entries = (team?.roster ?? [])
    .map((e) => ({ ...e, r: byId.get(e.player_id) }))
    .sort((a, b) => (slots[b.player_id] ? 1 : 0) - (slots[a.player_id] ? 1 : 0) || (b.r?.value ?? 0) - (a.r?.value ?? 0))
  const day = strength?.lineup.day
  return (
    <Card className="p-4">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">Roster</h2>
        {day && <span className="text-xs text-faint">{detail.source ? <><b className="text-[#ff6b6b]">Red</b>: your ESPN lineup · <b className="text-accent">orange</b>: our </> : 'Our '}best lineup for {shortDate(day, { weekday: 'short', month: 'short', day: 'numeric' })} · starts left this week</span>}
      </div>
      <div className="divide-y divide-line/60">
        {entries.map(({ player_id, slot, platform_slot, r }) => (
          <RosterRow key={player_id} id={player_id} r={r} lineupSlot={slots[player_id]} platformSlot={platform_slot} ir={slot === 'IR'} starts={starts[player_id]} onOpen={onOpen} />
        ))}
      </div>
    </Card>
  )
}

function RosterRow({ id, r, lineupSlot, platformSlot, ir, starts, onOpen }: {
  id: string; r?: Ranked; lineupSlot?: string; platformSlot?: string | null; ir: boolean; starts?: number; onOpen: (id: string) => void
}) {
  const badge = ir ? 'IR' : lineupSlot ?? 'BN'
  const espn = platformSlot ? (platformSlot === 'BENCH' ? 'BN' : platformSlot === 'UTIL' ? 'UT' : platformSlot) : null
  return (
    <button onClick={() => onOpen(id)} className="flex w-full items-center gap-3 py-2.5 text-left hover:bg-white/[0.02]">
      {espn && <span title="Slot in your ESPN lineup today" className={`w-11 shrink-0 rounded-md py-1 text-center text-[10px] font-bold ${espn !== 'BN' && espn !== 'IR' ? 'bg-[#d00]/20 text-[#ff6b6b]' : 'bg-white/5 text-faint'}`}>{espn}</span>}
      <span title="Our best lineup for the next game day" className={`w-11 shrink-0 rounded-md py-1 text-center text-[10px] font-bold ${lineupSlot ? 'bg-accent-soft text-accent' : 'bg-white/5 text-faint'}`}>{badge}</span>
      {r ? <Avatar player={r.player} size={34} /> : <span className="size-[34px] shrink-0 rounded-full bg-white/5" />}
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate font-semibold">{r?.player.name ?? 'Unranked player'}</span>
          {r && <InjuryTag player={r.player} />}
        </div>
        {r && <div className="flex items-center gap-1.5 text-xs text-muted"><PosChips r={r} /> {r.player.team}</div>}
      </div>
      <span className="num hidden w-20 text-right text-xs text-muted sm:inline">{starts != null ? `${starts.toFixed(1)} starts` : ''}</span>
      <span className="num w-14 text-right font-display text-xl font-bold">{r ? r.value.toFixed(1) : '—'}</span>
    </button>
  )
}

/** This week's real totals so far (completed days + today's live and final box scores), refreshed every minute. */
function LiveCard({ leagueId, myTeamId, sq }: { leagueId: number; myTeamId: number; sq: string }) {
  const [live, setLive] = useState<LiveMatchups | null>(null)
  useEffect(() => {
    let ctl = new AbortController()
    const load = () => {
      ctl.abort()
      ctl = new AbortController()
      fetchLiveMatchups(leagueId, sq, ctl.signal).then(setLive).catch(() => {})
    }
    load()
    const t = setInterval(load, 60_000)
    return () => {
      clearInterval(t)
      ctl.abort()
    }
  }, [leagueId, sq])
  const m = live?.matchups.find((x) => x.a.team_id === myTeamId || x.b.team_id === myTeamId)
  if (!live || !m) return null
  const mine = m.a.team_id === myTeamId ? m.a : m.b
  const opp = m.a.team_id === myTeamId ? m.b : m.a
  const lead = m.a.team_id === myTeamId ? m.leading : { a: m.leading.b, b: m.leading.a, ties: m.leading.ties }
  if (!mine.now.games && !opp.now.games) return null // nothing played yet this week
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">
          This week so far · <span className={lead.a > lead.b ? 'text-up' : lead.a < lead.b ? 'text-down' : 'text-gold'}>{lead.a}–{lead.b}{lead.ties ? `–${lead.ties}` : ''}</span>
        </h2>
        <span className="text-xs text-faint">
          real stats incl. today's games · {mine.now.games} vs {opp.now.games} games played{live.data_as_of ? ` · ${formatAsOf(live.data_as_of)}` : ''}
        </span>
      </div>
      <div className="scrollbar-none overflow-x-auto">
        <table className="num w-full min-w-[480px] text-sm">
          <thead>
            <tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold" />
              {live.keys.map((k) => <th key={k} className="px-1 py-2 font-semibold">{statLabel(k)}</th>)}
            </tr>
          </thead>
          <tbody>
            {[mine, opp].map((side) => (
              <tr key={side.team_id} className="border-t border-line/60">
                <td className={`px-4 py-2 font-semibold whitespace-nowrap ${side === mine ? 'text-accent' : ''}`}>{side.name}</td>
                {live.keys.map((k) => {
                  const other = side === mine ? opp : mine
                  const better = LOWER_IS_BETTER.includes(k as Cat) ? side.now[k] < other.now[k] : side.now[k] > other.now[k]
                  return <td key={k} className={`px-1 py-2 text-center ${better ? 'font-bold text-ink' : 'text-muted'}`}>{statFmt(k, side.now[k])}</td>
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- standings

interface StandingRow { team_id: number; name: string; logo: string | null; owners: string[]; w: number; l: number; t: number; pct: number; gb: number; pf: number | null; seed: number | null; playoff_pct: number | null }

/** Actual standings: the platform's own for synced leagues, otherwise from completed weeks (win %, then points for). */
function standings(p: PowerRankings): { rows: StandingRow[]; official: boolean } {
  const official = p.teams.some((t) => t.platform?.record)
  const rows = p.teams.map((t) => {
    const r = t.platform?.record
    const w = r ? r.wins : t.record.w
    const l = r ? r.losses : t.record.l
    const tt = r ? r.ties : t.record.t
    const games = w + l + tt
    return { team_id: t.team_id, name: t.name, logo: t.platform?.logo ?? null, owners: t.platform?.owners ?? [], w, l, t: tt, pct: games ? (w + tt / 2) / games : 0, gb: 0,
      pf: r ? r.pointsFor : t.points_for, seed: t.platform?.seed ?? null, playoff_pct: t.playoff_pct }
  })
  rows.sort((a, b) => (official && a.seed && b.seed ? a.seed - b.seed : b.pct - a.pct || (b.pf ?? 0) - (a.pf ?? 0)))
  const lead = rows[0]
  for (const r of rows) r.gb = lead ? ((lead.w - r.w) + (r.l - lead.l)) / 2 : 0
  return { rows, official }
}

function StandingsCard({ p, myTeamId, compact, onMore }: { p: PowerRankings; myTeamId: number; compact?: boolean; onMore?: () => void }) {
  const { rows, official } = standings(p)
  const points = p.scoring_type === 'points'
  const cats = !points && p.matchup_format === 'each_category'
  const meIdx = rows.findIndex((r) => r.team_id === myTeamId)
  // Compact: the top of the table plus your neighborhood.
  const shown = compact ? rows.filter((_, i) => i < 4 || Math.abs(i - meIdx) <= 1) : rows
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Standings</h2>
        <span className="text-xs text-faint">
          {official ? 'from ESPN' : 'from completed weeks'}{cats ? ' · records count category wins' : ''} · top {p.playoff_teams} make the playoffs
        </span>
      </div>
      <div className="scrollbar-none overflow-x-auto">
        <table className="num w-full min-w-[520px] text-sm">
          <thead>
            <tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold">#</th>
              <th className="px-2 py-2 text-left font-semibold">Team</th>
              <th className="px-2 py-2 text-right font-semibold">{cats ? 'W-L-T (cats)' : 'W-L-T'}</th>
              <th className="px-2 py-2 text-right font-semibold">Pct</th>
              <th className="px-2 py-2 text-right font-semibold">GB</th>
              {points && <th className="px-2 py-2 text-right font-semibold">Points for</th>}
              <th className="px-4 py-2 text-right font-semibold">Playoff odds</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => {
              const i = rows.indexOf(r)
              const me = r.team_id === myTeamId
              const gap = compact && i > 0 && rows.indexOf(shown[shown.indexOf(r) - 1]) !== i - 1
              return (
                <tr key={r.team_id}
                  className={`${i === p.playoff_teams && !gap ? 'border-t-2 border-dashed border-accent/40' : 'border-t border-line/60'} ${me ? 'bg-accent-soft' : ''}`}>
                  <td className="px-4 py-2 font-display text-lg font-bold text-faint">{gap ? <span className="mr-1 text-xs">⋯</span> : null}{i + 1}</td>
                  <td className="px-2 py-1.5">
                    <div className="flex items-center gap-2">
                      {r.logo && <img src={r.logo} alt="" loading="lazy" className="size-7 shrink-0 rounded-full bg-white/5 object-cover" />}
                      <div className="min-w-0">
                        <div className={`truncate font-semibold whitespace-nowrap ${me ? 'text-accent' : ''}`}>{r.name}</div>
                        {r.owners.length > 0 && <div className="truncate text-[11px] text-faint">{r.owners.join(', ')}</div>}
                      </div>
                    </div>
                  </td>
                  <td className="px-2 py-2 text-right">{r.w}-{r.l}{r.t ? `-${r.t}` : ''}</td>
                  <td className="px-2 py-2 text-right text-muted">{r.pct.toFixed(3).replace(/^0/, '')}</td>
                  <td className="px-2 py-2 text-right text-muted">{r.gb === 0 ? '—' : r.gb.toFixed(1).replace(/\.0$/, '')}</td>
                  {points && <td className="px-2 py-2 text-right text-muted">{r.pf != null ? fmtFp(r.pf) : '—'}</td>}
                  <td className="px-4 py-1.5 text-right">
                    {r.playoff_pct == null ? '—' : (
                      <span className={`inline-block min-w-14 rounded-md px-1.5 py-1 text-xs font-semibold ${heatFromPct(r.playoff_pct)}`}>
                        {r.playoff_pct > 0.995 ? '>99%' : r.playoff_pct < 0.005 ? '<1%' : pct(r.playoff_pct)}
                      </span>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {compact && onMore && (
        <button onClick={onMore} className="w-full border-t border-line/60 py-2.5 text-sm font-semibold text-accent hover:bg-white/[0.02]">
          Full standings, power rankings and how they're calculated →
        </button>
      )}
    </Card>
  )
}

function HowCalculated({ p }: { p: PowerRankings }) {
  const w = p.weights
  const full = p.configured_weights ?? w
  const ramping = full.record > 0 && w.record < full.record - 0.001
  const cats = p.scoring_type !== 'points' && p.matchup_format === 'each_category'
  return (
    <Card className="space-y-4 p-5 text-sm leading-relaxed">
      <h2 className="font-display text-xl font-bold uppercase">How these are calculated</h2>
      <div>
        <h3 className="font-bold">Power rankings</h3>
        <p className="mt-1 text-ink/85">Each team gets a score from three ingredients, each on a 0–100% scale:</p>
        <div className="num my-3 rounded-xl bg-white/[0.03] p-3 text-center font-mono text-[13px]">
          power = {pct(w.record)} × record + {pct(w.all_play)} × all-play + {pct(w.projected)} × projected
        </div>
        <ul className="list-disc space-y-1.5 pl-5 text-ink/85">
          <li><b>Record</b>: your win percentage so far{cats ? ', counting every category won, lost or tied' : ''} (ties count half).</li>
          <li><b>All-play</b>: the record you'd have if you'd played <i>every</i> team every completed week. It strips out schedule luck, which a real record can't.</li>
          <li><b>Projected</b>: looking forward. For every remaining week we build each roster's best daily lineup from player projections (injuries and return dates included), then compute the chance you'd beat each other team{cats ? ' in each category' : ''}. Averaged over the rest of the season.</li>
        </ul>
        <p className="mt-2 text-ink/85">
          {ramping
            ? <>Early on, results say little, so record and all-play start at zero and grow until the midpoint of the season ({Math.round((p.regular_season_weeks ?? 20) / 2)} weeks), up to {pct(full.record)} and {pct(full.all_play)}. Right now they're at {pct(w.record)} and {pct(w.all_play)}, and projections carry the rest.</>
            : <>These are the full-season weights: record {pct(full.record)}, all-play {pct(full.all_play)}, projected {pct(full.projected)}.</>}
          {' '}Tap a team in the power rankings to see its three ingredients.
        </p>
      </div>
      <div>
        <h3 className="font-bold">Playoff odds</h3>
        <ol className="mt-1 list-decimal space-y-1.5 pl-5 text-ink/85">
          <li>Start from the current standings{p.source ? ' (from ESPN)' : ''}.</li>
          <li>For every remaining matchup on the schedule, each team's week is a range, not a single number: the average comes from projected lineups, the spread from how much those players' stats vary game to game.</li>
          <li>Play out the rest of the season {p.sims.toLocaleString()} times, drawing every week at random from those ranges. Each simulated season also gives every team one random up- or down-swing ({pct(p.strength_sd_share ?? 0.07)} of its weekly output) that lasts all season: the injuries, trades and role changes no projection sees coming. Without it, odds would be far too confident.</li>
          <li>Rank each simulated final table by record (points for breaks ties) and see who finishes in the top {p.playoff_teams}.</li>
          <li><b>Playoff odds</b> = the share of seasons a team made it. <b>Projected seed</b> = its average finish.</li>
        </ol>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- waivers

const gainText = (w: Waivers, x: number) => (w.unit === 'fantasy points' ? `${fmtFpSigned(x)} FP` : `${x >= 0 ? '+' : ''}${x.toFixed(2)} cats`)

function PlayerChip({ id, name, byId, onOpen, sub }: { id: string; name: string; byId: Map<string, Ranked>; onOpen: (id: string) => void; sub?: React.ReactNode }) {
  const r = byId.get(id)
  return (
    <button onClick={() => onOpen(id)} className="flex min-w-0 items-center gap-2.5 text-left">
      {r ? <Avatar player={r.player} size={38} /> : <span className="size-[38px] shrink-0 rounded-full bg-white/5" />}
      <span className="min-w-0">
        <span className="flex items-center gap-1.5">
          <span className="truncate font-semibold hover:text-accent">{name}</span>
          {r && <InjuryTag player={r.player} />}
        </span>
        <span className="flex items-center gap-1.5 text-xs text-muted">{r && <PosChips r={r} />} {r?.player.team}{sub}</span>
      </span>
    </button>
  )
}

/** Overview: the single most useful waiver move, if there is one. */
function WaiverAlert({ w, loading, byId, onOpen, onMore }: { w: Waivers | null; loading: boolean; byId: Map<string, Ranked>; onOpen: (id: string) => void; onMore: () => void }) {
  if (loading) return <Card className="p-4 text-sm text-muted" aria-busy="true">Checking the waiver wire…</Card>
  if (!w || (!w.pickups.length && !w.drops.length)) return null
  const drop = w.drops[0]
  const pick = w.pickups.find((x) => x.injury_status !== 'out') ?? w.pickups[0]
  return (
    <Card className="overflow-hidden border-gold/40">
      <div className="flex items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Waiver wire</h2>
        <button onClick={onMore} className="text-sm font-semibold text-accent">All suggestions →</button>
      </div>
      <div className="grid gap-px bg-line/60 sm:grid-cols-2">
        {drop && (
          <div className="bg-card p-4">
            <div className="mb-2 text-[11px] font-bold uppercase tracking-widest text-gold">Consider dropping</div>
            <PlayerChip id={drop.player_id} name={drop.name} byId={byId} onOpen={onOpen} sub={<> · {drop.games_this_week} games this week</>} />
            <ul className="mt-2 space-y-0.5 text-xs text-muted">{drop.why.map((y) => <li key={y}>{y}</li>)}</ul>
          </div>
        )}
        {pick && (
          <div className="bg-card p-4">
            <div className="mb-2 text-[11px] font-bold uppercase tracking-widest text-up">Top pickup</div>
            <PlayerChip id={pick.player_id} name={pick.name} byId={byId} onOpen={onOpen} sub={<> · value {pick.value.toFixed(0)}</>} />
            <ul className="mt-2 space-y-0.5 text-xs text-muted">{pick.reasons.slice(0, 2).map((y) => <li key={y}>{y}</li>)}</ul>
          </div>
        )}
      </div>
    </Card>
  )
}

function WaiversTab({ w, error, byId, onOpen }: { w: Waivers | null; error: string | null; byId: Map<string, Ranked>; onOpen: (id: string) => void }) {
  if (error) return <Card className="p-5 text-sm text-down">Couldn't load waiver suggestions: {error}</Card>
  if (!w) return <Card className="p-8 text-center text-sm text-muted" aria-busy="true">Testing free agents against your roster for this week and the rest of the season…</Card>
  if (!w.week) return <Card className="p-5 text-sm text-muted">The regular season is over.</Card>
  const range = `${shortDate(w.week.start)} – ${shortDate(w.week.end)}`
  const noAdds = w.adds?.left_this_week === 0
  return (
    <div className="space-y-4">
      {!!w.ir_moves?.length && (
        <Card className="border-gold/40 p-4 text-sm">
          <div className="text-xs font-bold uppercase tracking-widest text-gold">Use your IR slot</div>
          <p className="mt-1 text-muted">
            {w.ir_moves.map((x, i) => (
              <span key={x.player_id}>{i > 0 && ', '}<b className="text-ink">{x.name}</b>{x.return ? ` (out until ${shortDate(x.return)})` : ' (out)'}</span>
            ))}{' '}
            {w.ir_moves.length === 1 ? 'is' : 'are'} Out and your league has a free IR spot: move to IR
            to open a roster spot without dropping anyone. Injured players who come back this season aren't suggested as drops for a one-week stream.
          </p>
        </Card>
      )}
      {w.adds && (
        <Card className={`flex flex-wrap items-center justify-between gap-2 p-4 ${noAdds ? 'border-down/40' : ''}`}>
          <div>
            <div className="text-xs font-bold uppercase tracking-widest text-muted">Your pickups (league rules)</div>
            <div className={`mt-0.5 text-sm font-semibold ${noAdds ? 'text-down' : ''}`}>{w.adds.text}</div>
          </div>
          <div className="text-right text-xs text-faint">
            {w.adds.type === 'WAIVERS_TRADITIONAL' ? `Waivers: dropped players clear in ${w.adds.waiver_hours ?? 24}h` : w.adds.type?.replace(/_/g, ' ').toLowerCase()}
            {w.adds.as_of && <div>as of the last sync, {formatAsOf(w.adds.as_of)}</div>}
          </div>
        </Card>
      )}
      {w.drops.length > 0 && (
        <Card className="border-gold/40 p-4">
          <h2 className="font-display text-xl font-bold uppercase">Drop candidates on your team</h2>
          <p className="mb-3 text-xs text-faint">Players a free agent beats, for the rest of the season or for this week's schedule.</p>
          <div className="divide-y divide-line/60">
            {w.drops.map((d) => (
              <div key={d.player_id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center">
                <div className="sm:w-64"><PlayerChip id={d.player_id} name={d.name} byId={byId} onOpen={onOpen} sub={<> · {d.games_this_week} games left this week</>} /></div>
                <ul className="flex-1 space-y-0.5 text-sm text-muted">{d.why.map((y) => <li key={y}>{y}</li>)}</ul>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Card className="overflow-hidden">
        <div className="p-4 pb-2">
          <h2 className="font-display text-xl font-bold uppercase">Best pickups</h2>
          <p className="text-xs text-faint">Rest of season. Ranked by value over the player you'd drop, plus minutes trend, injured teammates and league-wide add/drop activity.</p>
        </div>
        <div className="divide-y divide-line/60">
          {w.pickups.length === 0 && <p className="px-4 pb-4 text-sm text-muted">No free agent beats your roster right now.</p>}
          {w.pickups.map((x, i) => <WaiverItem key={x.player_id} x={x} w={w} rank={i + 1} byId={byId} onOpen={onOpen} />)}
        </div>
      </Card>

      <Card className="overflow-hidden">
        <div className="p-4 pb-2">
          <h2 className="font-display text-xl font-bold uppercase">Streamers for week {w.week.number}</h2>
          <p className="text-xs text-faint">{range} · {w.week.days_left} days left{w.opponent ? ` · vs ${w.opponent}` : ''}. Gain = your projected {w.unit === 'fantasy points' ? 'fantasy points' : 'categories won'} this week with the swap, lineups re-optimized day by day.</p>
        </div>
        <div className="divide-y divide-line/60">
          {w.streamers.length === 0 && <p className="px-4 pb-4 text-sm text-muted">{noAdds ? "You've used every pickup your league allows this week. These suggestions return when your limit resets." : 'No stream beats your current roster this week by a meaningful margin.'}</p>}
          {w.streamers.map((x, i) => <WaiverItem key={x.player_id} x={x} w={w} rank={i + 1} byId={byId} onOpen={onOpen} stream />)}
        </div>
      </Card>

      <p className="px-1 text-xs text-faint">
        Every swap is tested by the same team model as trades and matchups.
        {!w.sentiment_available && ' Add/drop activity was unavailable just now, so it is left out.'}
      </p>
    </div>
  )
}

function WaiverItem({ x, w, rank, byId, onOpen, stream }: { x: WaiverRow; w: Waivers; rank: number; byId: Map<string, Ranked>; onOpen: (id: string) => void; stream?: boolean }) {
  const s = x.signals
  const trend = s.min_recent != null && s.min_season != null ? s.min_recent - s.min_season : null
  return (
    <div className="flex flex-col gap-3 p-4 sm:flex-row">
      <div className="flex items-start gap-3 sm:w-72">
        <span className="num w-5 pt-2 text-center font-display text-lg font-bold text-faint">{rank}</span>
        <PlayerChip id={x.player_id} name={x.name} byId={byId} onOpen={onOpen} sub={<> · value {x.value.toFixed(0)}</>} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap gap-1.5 text-[11px] font-semibold">
          <Pill tone={stream ? 'up' : undefined}>{x.games_this_week} games this week</Pill>
          <Pill tone={x.week_gain > 0 ? 'up' : x.week_gain < 0 ? 'down' : undefined}>{gainText(w, x.week_gain)} this week</Pill>
          {!stream && <Pill tone={x.ros_gain > 0 ? 'up' : 'down'}>{x.ros_gain >= 0 ? '+' : ''}{x.ros_gain.toFixed(0)} value</Pill>}
          {trend != null && Math.abs(trend) >= 2 && <Pill tone={trend > 0 ? 'up' : 'down'}>{trend > 0 ? '▲' : '▼'} {s.min_recent!.toFixed(0)} min last 5</Pill>}
          {s.owned != null && <Pill tone={(s.owned_change ?? 0) >= 2 ? 'up' : (s.owned_change ?? 0) <= -3 ? 'down' : undefined}>{s.owned.toFixed(0)}% owned{s.owned_change ? ` (${s.owned_change > 0 ? '+' : ''}${s.owned_change.toFixed(1)})` : ''}</Pill>}
        </div>
        <ul className="mt-1.5 space-y-0.5 text-xs text-muted">{x.reasons.map((y) => <li key={y}>{y}</li>)}</ul>
      </div>
      <div className="shrink-0 text-xs sm:w-40 sm:text-right">
        <div className="font-bold uppercase tracking-widest text-faint">Drop</div>
        <button onClick={() => onOpen(x.drop.player_id)} className="font-semibold hover:text-accent">{x.drop.name}</button>
        <div className="text-faint">value {x.drop.value.toFixed(0)} · {x.drop.games_this_week} games</div>
      </div>
    </div>
  )
}

function Pill({ children, tone }: { children: React.ReactNode; tone?: 'up' | 'down' }) {
  return <span className={`num rounded-full px-2 py-0.5 ${tone === 'up' ? 'bg-up/15 text-up' : tone === 'down' ? 'bg-down/15 text-down' : 'bg-white/5 text-muted'}`}>{children}</span>
}

// ---------------------------------------------------------------- league activity

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : '')

function ActivityTab({ leagueId, detail, myTeamId, byId, onOpen }: {
  leagueId: number; detail: LeagueDetail; myTeamId: number; byId: Map<string, Ranked>; onOpen: (id: string) => void
}) {
  const { leagueVersion } = useData()
  const act = useLeagueFetch(`act:${leagueId}:${leagueVersion}`, (sig) => fetchActivity(leagueId, 'all', sig))
  const [view, setView] = useState<'trades' | 'moves'>('trades')
  const [team, setTeam] = useState<number | 'all'>('all')
  if (!detail.source) {
    return <Card className="p-5 text-sm text-muted">League activity comes from your platform. <Link to="/league" className="text-accent">Connect your ESPN league</Link> to see its trades, adds and drops.</Card>
  }
  if (act.error) return <Card className="p-5 text-sm text-down">Couldn't load league activity: {act.error}</Card>
  if (!act.data) return <Loading />
  const name = (id: number | null) => detail.teams.find((t) => t.team_id === id)?.name ?? 'Free agency'
  const rows = act.data.items.filter((x) => (view === 'trades' ? x.kind === 'trade' : x.kind !== 'trade') && (team === 'all' || x.teams.some((t) => t.team_id === team)))
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Segmented value={view} onChange={setView} options={[{ value: 'trades', label: 'Trades' }, { value: 'moves', label: 'Adds & drops' }]} />
        <Select label="Team" value={team} onChange={(v) => setTeam(v === 'all' ? 'all' : Number(v))}
          options={[{ value: 'all', label: 'All teams' }, ...detail.teams.map((t) => ({ value: t.team_id, label: t.team_id === myTeamId ? `${t.name} (you)` : t.name }))]} />
        <span className="text-xs text-faint">From ESPN · synced {formatAsOf(detail.source.synced_at)}</span>
      </div>
      {rows.length === 0 && <Card className="p-5 text-sm text-muted">Nothing here yet.</Card>}
      {view === 'trades' ? rows.map((x) => (
        <Card key={x.id} className="overflow-hidden">
          <div className="flex flex-wrap items-baseline justify-between gap-2 px-4 pt-3 text-xs text-faint">
            <span>{when(x.at)}{x.verdict && <> · <b className={x.verdict.winner == null ? 'text-gold' : x.verdict.winner === myTeamId ? 'text-up' : x.teams.some((t) => t.team_id === myTeamId) ? 'text-down' : 'text-ink'}>{x.verdict.label}</b></>}</span>
            <span className={`rounded px-1.5 py-0.5 font-bold ${x.status === 'completed' ? 'bg-up/15 text-up' : x.status === 'vetoed' ? 'bg-down/15 text-down' : 'bg-gold/15 text-gold'}`}>
              {x.status === 'completed' ? 'Completed' : x.status === 'vetoed' ? 'Vetoed' : 'In review'}
            </span>
          </div>
          <div className="grid gap-px bg-line/60 sm:grid-cols-2">
            {x.teams.map((t) => {
              const got = x.players.filter((p) => p.to_team === t.team_id)
              const dropped = x.players.filter((p) => p.from_team === t.team_id && p.to_team == null)
              return (
                <div key={t.team_id} className={`bg-card p-4 ${t.team_id === myTeamId ? 'bg-accent-soft' : ''}`}>
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-bold">{t.name} <span className="font-normal text-faint">received</span></span>
                    {x.verdict && <TradeSide v={x.verdict} team={t.team_id} />}
                  </div>
                  <div className="space-y-2">
                    {got.map((p, i) => <ActivityPlayer key={i} p={p} byId={byId} onOpen={onOpen} />)}
                    {dropped.map((p, i) => <div key={`d${i}`} className="text-xs text-faint">Dropped {p.name ?? 'a player'} to make room</div>)}
                  </div>
                </div>
              )
            })}
          </div>
        </Card>
      )) : (
        <Card className="divide-y divide-line/60">
          {rows.map((x) => (
            <div key={x.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2.5 text-sm">
              <span className="num w-14 shrink-0 text-xs text-faint">{when(x.at)}</span>
              <span className={`w-44 shrink-0 truncate font-semibold ${x.teams[0]?.team_id === myTeamId ? 'text-accent' : ''}`}>{x.teams[0]?.name ?? name(null)}</span>
              <span className="flex flex-1 flex-wrap gap-x-4 gap-y-1">
                {x.players.map((p, i) => (
                  <span key={i} className="flex items-center gap-1.5">
                    <span className={`text-xs font-bold ${p.type === 'ADD' ? 'text-up' : 'text-down'}`}>{p.type === 'ADD' ? '+' : '−'}</span>
                    {p.player_id ? <button onClick={() => onOpen(p.player_id!)} className="hover:text-accent">{p.name}</button> : <span className="text-faint">{p.name ?? 'Unknown player'}</span>}
                    {x.kind === 'waiver' && p.type === 'ADD' && <span className="text-[10px] text-faint">waivers</span>}
                  </span>
                ))}
              </span>
            </div>
          ))}
        </Card>
      )}
      {view === 'trades' && (
        <p className="px-1 text-xs text-faint">
          Winning / losing is today's verdict from the trade engine: how much each team's rest-of-season weekly win chances would drop if
          the trade were undone (players who've moved on count as if still there; open roster spots count as streaming spots).
          “FP since” is what the incoming players have actually scored since the trade. Player values are today's.
        </p>
      )}
    </div>
  )
}

/** One side's result: winning/losing badge, what the trade is worth to it today, and points since (points leagues). */
function TradeSide({ v, team }: { v: NonNullable<ActivityItem['verdict']>; team: number }) {
  const g = v.gains[String(team)] ?? 0
  const winning = v.winner === team
  const losing = v.winner != null && v.winner !== team
  const fp = v.fp_since?.[String(team)]
  return (
    <span className="flex flex-wrap items-center gap-1.5 text-[11px]">
      <span className={`rounded px-1.5 py-0.5 font-bold ${winning ? 'bg-up/15 text-up' : losing ? 'bg-down/15 text-down' : 'bg-gold/15 text-gold'}`}>
        {winning ? 'Winning' : losing ? 'Losing' : v.label === 'Even so far' ? 'Even' : 'Better off'}
      </span>
      <span className={`num ${g >= 0 ? 'text-up' : 'text-down'}`} title="What this trade is worth to the team today: the change in its weekly win chances if it were undone (rest of season)">
        {g >= 0 ? '+' : '−'}{Math.abs(g).toFixed(1)} {v.unit}
      </span>
      {fp != null && <span className="num text-faint" title="Fantasy points the players this team received have scored since the trade (every game, lineup choices aside)">· {fmtFp(fp)} FP since</span>}
    </span>
  )
}

function ActivityPlayer({ p, byId, onOpen }: { p: ActivityItem['players'][number]; byId: Map<string, Ranked>; onOpen: (id: string) => void }) {
  const r = p.player_id ? byId.get(p.player_id) : undefined
  if (!p.player_id || !r) return <div className="text-sm text-muted">{p.name ?? 'Unknown player'}</div>
  return (
    <div className="flex items-center justify-between gap-2">
      <PlayerChip id={p.player_id} name={r.player.name} byId={byId} onOpen={onOpen} />
      <span className="num font-display text-lg font-bold">{r.value.toFixed(0)}</span>
    </div>
  )
}
