import { RosterControls, arrange, metric, strongest, useRosterView } from '../components/RosterControls'
import { Fragment, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { CAT_LABEL, type Cat, type Ranked } from '../lib/values'
import { LOWER_IS_BETTER } from '../lib/league'
import { useData, useRankings, useSettings } from '../lib/settings'
import { cacheGet, cacheSet, useCachedFetch } from '../lib/cache'
import { fmtCat } from '../lib/leagueData'
import { heatFromPct, heatFromRank } from '../lib/colors'
import {
  errorMessage, fetchActivity, fetchLiveMatchups, fetchPowerRankings, fetchTeamStrength, fetchWaivers, formatAsOf, resyncLeague, scoringQuery,
  type ActivityItem, type GameOpponent, type Waivers, type WaiverRow, type LeagueDetail, type LiveMatchups, type PowerRankings,
  type DailyDay, type LeagueSource, type LockInRow, type Record3, type TeamStrength,
} from '../lib/api'
import { Avatar, Card, HeatLegend, InjuryTag, PosChips, SectionTitle, Segmented } from '../components/ui'
import PlayerCard from '../components/PlayerCard'
import { fmtFp, fmtFpSigned } from '../lib/format'

/** Fetch something derived from the league; refetches when the league, team or underlying data changes. */
const ordinal = (n: number) => `${n}${['th', 'st', 'nd', 'rd'][(n % 100 >= 11 && n % 100 <= 13) || n % 10 > 3 ? 0 : n % 10]}`
const oddsText = (p: number) => (p > 0.995 ? '>99%' : p < 0.005 ? '<1%' : pct(p))
const rec = (r: Record3 | null | undefined) => (r ? `${r.w}-${r.l}${r.t ? `-${r.t}` : ''}` : '—')
const pct = (x: number | null | undefined, digits = 0) => (x == null ? '—' : `${(x * 100).toFixed(digits)}%`)
const platformName = (src?: LeagueSource | null) => (src?.platform === 'sleeper' ? 'Sleeper' : 'ESPN')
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

/** Before a league is imported: the tabs, grayed out, and the one thing to do. */
function NoLeague() {
  return (
    <div>
      <SectionTitle>My Team</SectionTitle>
      <div className="mb-4 flex flex-wrap gap-1 opacity-40" aria-hidden>
        {TABS.map((t) => <span key={t.id} className="cursor-not-allowed rounded-lg border border-line px-3 py-1.5 text-sm font-semibold text-muted">{t.label}</span>)}
      </div>
      <Card className="p-8 text-center">
        <p className="font-semibold">Import your league to see your team.</p>
        <p className="mt-1 text-sm text-muted">Matchups, waivers, standings and trades all need your league's rosters.</p>
        <Link to="/league" className="mt-4 inline-block rounded-xl bg-accent px-4 py-2 text-sm font-bold text-black">Import a league</Link>
      </Card>
    </div>
  )
}

export default function Team() {
  const { leagueDetail, leagues, leagueVersion } = useData()
  const { leagueId, myTeamId, league } = useSettings()
  const [params, setParams] = useSearchParams()
  const tab: Tab = (TABS.find((t) => t.id === params.get('tab'))?.id) ?? 'overview'
  const go = (t: Tab) => setParams(t === 'overview' ? {} : { tab: t }, { replace: true })
  const [card, setCard] = useState<string | null>(null)
  const all = useRankings()
  const byId = useMemo(() => new Map(all.map((r) => [r.player.id, r])), [all])

  const sq = scoringQuery(league)
  // Each panel shows its last copy at once (even after a reload) and refetches only when the projections, the rosters
  // or the day change (D70).
  const v = leagueVersion
  const scope = (name: string) => (leagueId ? `${name}:${leagueId}:${name === 'power' ? '' : myTeamId}:${sq}` : null)
  const power = useCachedFetch(v && leagueId ? `${scope('power')}:${v}` : null, scope('power'), (sig) => fetchPowerRankings(leagueId!, sq, sig))
  const strength = useCachedFetch(v && leagueId && myTeamId ? `${scope('strength')}:${v}` : null, myTeamId ? scope('strength') : null,
    (sig) => fetchTeamStrength(leagueId!, myTeamId!, sq, sig))
  const waivers = useCachedFetch(v && leagueId && myTeamId ? `${scope('waivers')}:${v}` : null, myTeamId ? scope('waivers') : null,
    (sig) => fetchWaivers(leagueId!, myTeamId!, sq, sig))

  if (leagues && leagues.length === 0) return <NoLeague />
  if (!leagueDetail || !myTeamId) return <p className="py-20 text-center text-muted">Loading league…</p>
  const open = (id: string) => setCard(id)
  const cardR = card ? byId.get(card) : undefined

  return (
    <div className="space-y-4">
      <LeagueHeader detail={leagueDetail} />
      <nav aria-label="My Team sections" className="sticky top-14 z-20 -mx-4 border-b border-line/60 bg-bg/90 px-4 backdrop-blur-lg">
        <div role="tablist" className="grid grid-cols-3 gap-1 py-2 sm:flex sm:py-0">
          {TABS.map((t) => {
            const on = t.id === tab
            const badge = t.id === 'waivers' && waivers.data ? waivers.data.drops.length : 0
            return (
              <button key={t.id} role="tab" aria-selected={on} onClick={() => go(t.id)}
                className={`flex items-center justify-center gap-1.5 rounded-lg border px-1.5 py-1.5 text-xs font-semibold transition sm:justify-start sm:rounded-none sm:border-0 sm:border-b-2 sm:px-3 sm:py-2.5 sm:text-sm ${on ? 'border-accent bg-accent-soft text-accent sm:bg-transparent' : 'border-line text-muted hover:text-ink sm:border-transparent'}`}>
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
            {strength.data.lockin ? <LockInCard s={strength.data} onOpen={open} /> : <DailyCard s={strength.data} detail={leagueDetail} onOpen={open} />}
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
  const { myTeamId, setMyTeamId, reloadLeague } = useSettings()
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
            {src && <span className="mr-1.5 rounded px-1.5 py-0.5 text-[10px] font-bold text-white" style={{ background: src.platform === 'sleeper' ? '#14b8a6' : '#d00' }}>{platformName(src)}</span>}
            {scoring} · {detail.num_teams} teams · {st.playoff_teams} make the playoffs
            {detail.current_week != null && ` · Week ${detail.current_week} of ${st.regular_season_weeks}`}
          </>
        }
      >
        {detail.name}
      </SectionTitle>
      <div className="flex flex-wrap items-center gap-2">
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
      {/* Phones: wrap to two lines rather than cutting the text off */}
      <div className="line-clamp-2 text-xs font-bold uppercase tracking-wider text-muted sm:truncate sm:tracking-widest">{label}</div>
      <div className={`num mt-1 font-display text-3xl font-bold ${tone === 'up' ? 'text-up' : tone === 'down' ? 'text-down' : ''}`}>{value}</div>
      <div className="line-clamp-2 text-xs text-faint sm:truncate">{sub}</div>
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
        <div className="hscroll">
          <table className="num w-full text-sm sm:min-w-[480px]">
            <thead>
              <tr className="text-xs text-muted">
                <th className="px-4 py-2 text-left font-semibold">{detail.scoring_type === 'points' ? '' : 'Category'}</th>
                <th className="px-2 py-2 text-right font-semibold">You</th>
                <th className="max-w-[6rem] truncate px-2 py-2 text-right font-semibold sm:max-w-none">{opp.name}</th>
                <th className="px-2 py-2 text-left font-semibold sm:w-1/3 sm:px-4"><span className="sm:hidden">Win</span><span className="hidden sm:inline">Chance you win it</span></th>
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
                    <td className="px-2 py-1.5 sm:px-4">
                      <div className="flex items-center gap-2">
                        <div className="relative hidden h-2 flex-1 overflow-hidden rounded-full bg-white/5 sm:block" role="img" aria-label={`${pct(p)} chance`}>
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

// Day-by-day projections behind the weekly numbers (D70).
const DAILY_STATS: { k: string; label: string }[] = [
  { k: 'pts', label: 'PTS' }, { k: 'reb', label: 'REB' }, { k: 'ast', label: 'AST' }, { k: 'stl', label: 'STL' },
  { k: 'blk', label: 'BLK' }, { k: 'fg3m', label: '3PM' }, { k: 'tov', label: 'TO' },
]

function DailyCard({ s, detail, onOpen }: { s: TeamStrength; detail: LeagueDetail; onOpen: (id: string) => void }) {
  const days = s.daily?.me ?? []
  const [day, setDay] = useState<string | null>(null)
  const points = detail.scoring_type === 'points'
  if (!s.daily || days.length === 0) return null
  const cur = days.find((d) => d.date === day) ?? days[0]
  const oppDay = s.daily.opp?.find((d) => d.date === cur.date) ?? null
  const remaining = (list: DailyDay[] | null | undefined) => (list ?? []).reduce((a, d) => a + (d.fpts ?? 0), 0)
  const soFar = s.daily.so_far
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Day by day</h2>
        <span className="text-xs text-faint">starters only</span>
      </div>
      {points && (
        <div className="num grid gap-2 px-4 pb-2 text-xs text-muted sm:grid-cols-2">
          {([['You', soFar.me, s.daily.me], [s.opponent?.name ?? 'Opponent', soFar.opp, s.daily.opp]] as const).map(([who, sf, list]) => (
            <div key={who} className="rounded-lg bg-white/[0.03] px-3 py-2">
              <b className="text-ink">{who}</b>: {sf ? <>{fmtFp(sf.fpts ?? 0)} scored + </> : null}{fmtFp(remaining(list))} projected
              {' = '}<b className="text-ink">{fmtFp((sf?.fpts ?? 0) + remaining(list))}</b>
            </div>
          ))}
        </div>
      )}
      <div className="hscroll flex gap-1.5 px-4 pb-3">
        {days.map((d) => {
          const on = d.date === cur.date
          const opp = s.daily?.opp?.find((x) => x.date === d.date)
          return (
            <button key={d.date} onClick={() => setDay(d.date)} aria-pressed={on}
              className={`shrink-0 rounded-xl border px-3 py-1.5 text-left text-xs transition ${on ? 'border-accent bg-accent-soft' : 'border-line hover:border-muted'}`}>
              <div className={`font-semibold ${on ? 'text-accent' : ''}`}>{shortDate(d.date, { weekday: 'short', month: 'short', day: 'numeric' })}</div>
              <div className="num text-faint">
                {points ? <>{fmtFp(d.fpts ?? 0)}{opp ? <> vs {fmtFp(opp.fpts ?? 0)}</> : null}</> : `${d.players.filter((p) => p.slot).length} starters`}
              </div>
            </button>
          )
        })}
      </div>
      <div className="grid gap-px bg-line/60 lg:grid-cols-2">
        <DailyTeam title="You" d={cur} points={points} onOpen={onOpen} />
        {oppDay && <DailyTeam title={s.opponent?.name ?? 'Opponent'} d={oppDay} points={points} onOpen={onOpen} />}
      </div>
    </Card>
  )
}

// Lock-in weeks (D75): one game per player counts, so the week is a plan of when to lock each score.
function LockInCard({ s, onOpen }: { s: TeamStrength; onOpen: (id: string) => void }) {
  const li = s.lockin!
  const total = (rows: LockInRow[] | null) => (rows ?? []).filter((r) => r.slot).reduce((a, r) => a + r.value, 0)
  return (
    <Card className="overflow-hidden">
      <div className="flex flex-wrap items-baseline justify-between gap-2 p-4 pb-2">
        <h2 className="font-display text-xl font-bold uppercase">Lock-in plan</h2>
        <span className="text-xs text-faint">one game per player counts</span>
      </div>
      <div className="num grid gap-2 px-4 pb-3 text-xs text-muted sm:grid-cols-2">
        {([['You', li.so_far.me, li.me], [s.opponent?.name ?? 'Opponent', li.so_far.opp, li.opp]] as const).map(([who, sf, rows]) => rows && (
          <div key={who} className="rounded-lg bg-white/[0.03] px-3 py-2">
            <b className="text-ink">{who}</b>: {sf ? <>{fmtFp(sf.fpts ?? 0)} now · </> : null}<b className="text-ink">{fmtFp(total(rows))}</b> by Sunday
          </div>
        ))}
      </div>
      <div className="grid gap-px bg-line/60 lg:grid-cols-2">
        <LockInTeam title="You" rows={li.me} onOpen={onOpen} />
        {li.opp && <LockInTeam title={s.opponent?.name ?? 'Opponent'} rows={li.opp} onOpen={onOpen} />}
      </div>
    </Card>
  )
}

function lockAdvice(r: LockInRow): { text: string; tone: string } {
  if (r.locked) return { text: `Locked ${fmtFp(r.current ?? 0)}`, tone: 'text-muted' }
  if (r.lock_now) return { text: `Lock ${fmtFp(r.current ?? 0)} now`, tone: 'font-semibold text-up' }
  if (!r.next) return { text: r.current != null ? `Final ${fmtFp(r.current)}` : 'No games left', tone: 'text-faint' }
  const day = shortDate(r.next.date, { weekday: 'short' })
  if (r.next.lock_at == null) return { text: `${day}: last game, counts as is`, tone: 'text-muted' }
  return { text: `${day}: lock if ${fmtFp(Math.ceil(r.next.lock_at * 2) / 2)}+`, tone: 'text-ink' }
}

function LockInTeam({ title, rows, onOpen }: { title: string; rows: LockInRow[]; onOpen: (id: string) => void }) {
  return (
    <div className="bg-card">
      <div className="flex items-baseline justify-between px-4 pt-3 pb-1">
        <span className="font-semibold">{title}</span>
        <span className="text-[10px] font-semibold uppercase tracking-wider text-muted">now · expected</span>
      </div>
      <table className="w-full text-sm">
        <tbody>
          {rows.map((r) => {
            const a = lockAdvice(r)
            return (
              <tr key={r.player_id} onClick={() => onOpen(r.player_id)} className={`cursor-pointer border-t border-line/40 hover:bg-white/[0.03] ${r.slot ? '' : 'text-faint'}`}>
                <td className="w-10 py-1.5 pl-4 text-[10px] font-bold text-muted">{r.slot ?? 'BN'}</td>
                <td className="py-1.5 pr-2">
                  <span className="font-semibold">{r.name}</span>
                  <span className="ml-1.5 text-[11px] text-faint">
                    {r.nba_team}{r.next?.opp && <> <Opponent o={r.next.opp} /></>}
                    {r.next && r.next.p_play < 0.85 ? ` · ${Math.round(r.next.p_play * 100)}% to play` : ''}
                  </span>
                  <div className={`text-[11px] ${a.tone}`}>{a.text}</div>
                </td>
                <td className="num py-1.5 pr-2 text-right text-muted">{r.current != null ? fmtFp(r.current) : '–'}</td>
                <td className="num py-1.5 pr-4 text-right font-semibold">{fmtFp(r.value)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/** "vs BOS" (home) / "@ BOS" (away). */
function Opponent({ o }: { o: GameOpponent }) {
  return <span>{o.home ? 'vs' : '@'} {o.team}</span>
}

function DailyTeam({ title, d, points, onOpen }: { title: string; d: DailyDay; points: boolean; onOpen: (id: string) => void }) {
  const starters = d.players.filter((p) => p.slot)
  const bench = d.players.filter((p) => !p.slot)
  const line = (st: Record<string, number>) => (st.fga ? `${((st.fgm / st.fga) * 100).toFixed(0)}% FG` : '')
  const row = (p: DailyDay['players'][number], benched: boolean) => (
    <tr key={p.player_id} onClick={() => onOpen(p.player_id)} className={`cursor-pointer border-t border-line/40 hover:bg-white/[0.03] ${benched ? 'text-faint' : ''}`}>
      <td className="w-10 py-1.5 pl-4 text-[10px] font-bold text-muted">{p.slot ?? 'BN'}</td>
      <td className="py-1.5 pr-2">
        <span className="font-semibold">{p.name}</span>
        <span className="ml-1.5 text-[11px] text-faint">{p.nba_team}{p.opp && <> <Opponent o={p.opp} /></>}{p.p_play < 0.85 ? ` · ${Math.round(p.p_play * 100)}% to play` : ''}</span>
      </td>
      {points ? (
        <td className="num py-1.5 pr-4 text-right font-semibold">{fmtFp(p.fpts ?? 0)}</td>
      ) : (
        <>
          {DAILY_STATS.map((c) => <td key={c.k} className="num px-1 py-1.5 text-right">{p.stats[c.k].toFixed(1)}</td>)}
          <td className="num py-1.5 pr-4 text-right text-muted">{line(p.stats)}</td>
        </>
      )}
    </tr>
  )
  return (
    <div className="bg-card">
      <div className="flex items-baseline justify-between px-4 pt-3 pb-1">
        <span className="font-semibold">{title}</span>
        <span className="num text-xs text-muted">
          {points ? <><b className="text-ink">{fmtFp(d.fpts ?? 0)}</b> projected</> : DAILY_STATS.slice(0, 3).map((c) => `${d.totals[c.k].toFixed(1)} ${c.label}`).join(' · ')}
        </span>
      </div>
      <div className="hscroll">
        <table className={`w-full text-sm ${points ? '' : 'min-w-[560px]'}`}>
          {!points && (
            <thead>
              <tr className="text-[10px] text-muted">
                <th /><th />
                {DAILY_STATS.map((c) => <th key={c.k} className="px-1 py-1 text-right font-semibold">{c.label}</th>)}
                <th className="pr-4 text-right font-semibold">FG%</th>
              </tr>
            </thead>
          )}
          <tbody>
            {starters.map((p) => row(p, false))}
            {!points && starters.length > 0 && (
              <tr className="border-t border-line text-xs font-semibold">
                <td className="pl-4" /><td className="py-1.5">Starters</td>
                {DAILY_STATS.map((c) => <td key={c.k} className="num px-1 text-right">{d.totals[c.k].toFixed(1)}</td>)}
                <td className="num pr-4 text-right">{line(d.totals)}</td>
              </tr>
            )}
            {bench.map((p) => row(p, true))}
            {d.players.length === 0 && <tr><td colSpan={10} className="px-4 py-3 text-xs text-faint">No games.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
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
          Tap a team for its breakdown
        </span>
      </div>
      <div className="hscroll">
        <table className="pin-2 num w-full min-w-[640px] text-sm">
          <thead>
            <tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold">#</th>
              <th className="px-2 py-2 text-left font-semibold">Team</th>
              <th className="px-2 py-2 text-right font-semibold">Record</th>
              <th className="px-2 py-2 text-right font-semibold" title="Record if you'd played every team every week">All-play</th>
              <th className="px-2 py-2 text-right font-semibold" title="Projected win % vs. the league, rest of season">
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
      <div className="hscroll">
        <table className="num w-full text-sm" style={{ minWidth: keys.length > 3 ? 160 + 56 * keys.length : undefined }}>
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
  const points = detail.scoring_type === 'points'
  const cats = (detail.settings.categories ?? []).filter((c): c is Cat => c in CAT_LABEL)
  const [view, setView] = useRosterView(points, cats)
  const items = (team?.roster ?? []).map((e) => ({ ...e, r: byId.get(e.player_id), starts: starts[e.player_id] }))
  const groups = arrange(items, view, cats)
  const day = strength?.lineup.day
  return (
    <Card className="p-4">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">Roster</h2>
        {day && <span className="text-xs text-faint">{detail.source ? <><b className="text-[#ff6b6b]">Red</b>: your {platformName(detail.source)} lineup · <b className="text-accent">orange</b>: best </> : 'Best '}lineup for {shortDate(day, { weekday: 'short', month: 'short', day: 'numeric' })}</span>}
      </div>
      <div className="mb-2"><RosterControls view={view} onChange={setView} points={points} cats={cats} /></div>
      {groups.map((g) => (
        <div key={g.label || 'all'}>
          {g.label && <div className="mt-3 border-b border-line/60 pb-1 text-[11px] font-bold uppercase tracking-wide text-faint">{g.label} · {g.items.length}</div>}
          <div className="divide-y divide-line/60">
            {g.items.map(({ player_id, slot, platform_slot, r, starts: st }) => (
              <RosterRow key={player_id} id={player_id} r={r} lineupSlot={slots[player_id]} platformSlot={platform_slot} ir={slot === 'IR'} starts={st}
                metric={metric({ player_id, r }, view, cats)} best={points ? [] : strongest(r, cats)} onOpen={onOpen} />
            ))}
          </div>
        </div>
      ))}
    </Card>
  )
}

function RosterRow({ id, r, lineupSlot, platformSlot, ir, starts, metric: m, best, onOpen }: {
  id: string; r?: Ranked; lineupSlot?: string; platformSlot?: string | null; ir: boolean; starts?: number
  metric: { text: string; title: string }; best: Cat[]; onOpen: (id: string) => void
}) {
  const badge = ir ? 'IR' : lineupSlot ?? 'BN'
  const espn = platformSlot ? (platformSlot === 'BENCH' ? 'BN' : platformSlot === 'UTIL' ? 'UT' : platformSlot) : null
  return (
    <button onClick={() => onOpen(id)} className="flex w-full items-center gap-3 py-2.5 text-left hover:bg-white/[0.02]">
      {espn && <span title="Your lineup today" className={`w-11 shrink-0 rounded-md py-1 text-center text-[10px] font-bold ${espn !== 'BN' && espn !== 'IR' ? 'bg-[#d00]/20 text-[#ff6b6b]' : 'bg-white/5 text-faint'}`}>{espn}</span>}
      <span title="Best lineup for the next game day" className={`w-11 shrink-0 rounded-md py-1 text-center text-[10px] font-bold ${lineupSlot ? 'bg-accent-soft text-accent' : 'bg-white/5 text-faint'}`}>{badge}</span>
      {r ? <Avatar player={r.player} size={34} /> : <span className="size-[34px] shrink-0 rounded-full bg-white/5" />}
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate font-semibold">{r?.player.name ?? 'Unranked player'}</span>
          {r && <InjuryTag player={r.player} />}
        </div>
        {r && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
            <PosChips r={r} /> {r.player.team}
            {best.map((c) => <span key={c} title="Strongest categories" className="rounded bg-up/10 px-1 text-[10px] font-bold text-up">{CAT_LABEL[c]}</span>)}
          </div>
        )}
      </div>
      <span className="num hidden w-20 text-right text-xs text-muted sm:inline">{starts != null ? `${starts.toFixed(1)} starts` : ''}</span>
      <span title={m.title} className="num w-14 text-right font-display text-xl font-bold">{m.text}</span>
    </button>
  )
}

/** This week's real totals so far (completed days + today's live and final box scores), refreshed every minute. */
function LiveCard({ leagueId, myTeamId, sq }: { leagueId: number; myTeamId: number; sq: string }) {
  const liveKey = `live:${leagueId}:${sq}`
  const [live, setLive] = useState<LiveMatchups | null>(() => cacheGet<LiveMatchups>(liveKey))
  useEffect(() => {
    let ctl = new AbortController()
    const load = () => {
      if (document.visibilityState !== 'visible') return
      ctl.abort()
      ctl = new AbortController()
      fetchLiveMatchups(leagueId, sq, ctl.signal).then((l) => { setLive(l); cacheSet(liveKey, l, false) }).catch(() => {})
    }
    load()
    const t = setInterval(load, 60_000)
    return () => {
      clearInterval(t)
      ctl.abort()
    }
  }, [leagueId, sq, liveKey])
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
          {mine.now.games} vs {opp.now.games} games played{live.data_as_of ? ` · ${formatAsOf(live.data_as_of)}` : ''}
        </span>
      </div>
      <div className="hscroll">
        {/* Wide only when there are many stats: a points league is one column and fits any phone. */}
        <table className="num w-full text-sm" style={{ minWidth: live.keys.length > 3 ? 150 + 42 * live.keys.length : undefined }}>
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
          {official ? `from ${platformName(p.source)}` : 'from completed weeks'}{cats ? ' · records count category wins' : ''} · top {p.playoff_teams} make the playoffs
        </span>
      </div>
      <div className="hscroll">
        <table className="pin-2 num w-full min-w-[520px] text-sm">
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
          Full standings →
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
    <Card className="space-y-3 p-5 text-sm leading-relaxed">
      <h2 className="font-display text-xl font-bold uppercase">How it works</h2>
      <p className="text-ink/85">
        <b>Power</b> = {pct(w.record)} record + {pct(w.all_play)} all-play + {pct(w.projected)} projected.
        {ramping && <> Record and all-play count for more as the season goes on (up to {pct(full.record)} and {pct(full.all_play)} at week {Math.round((p.regular_season_weeks ?? 20) / 2)}).</>}
      </p>
      <ul className="list-disc space-y-1 pl-5 text-ink/85">
        <li><b>Record</b>: win % so far{cats ? ' by category' : ''}.</li>
        <li><b>All-play</b>: your record if you played every team every week. Takes out schedule luck.</li>
        <li><b>Projected</b>: your odds of beating each team in the weeks left.</li>
      </ul>
      <p className="text-ink/85">
        <b>Playoff odds</b>: the rest of the season played out {p.sims.toLocaleString()} times. Odds are how often a team finishes top {p.playoff_teams}; seed is where it finishes on average.
      </p>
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
  if (!w) return <Card className="p-8 text-center text-sm text-muted" aria-busy="true">Loading waivers…</Card>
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
            {w.ir_moves.length === 1 ? 'is' : 'are'} out and you have an open IR spot. Move {w.ir_moves.length === 1 ? 'them' : 'them'} to IR to free a roster spot.
          </p>
        </Card>
      )}
      {w.adds && (
        <Card className={`flex flex-wrap items-center justify-between gap-2 p-4 ${noAdds ? 'border-down/40' : ''}`}>
          <div>
            <div className="text-xs font-bold uppercase tracking-widest text-muted">Pickups</div>
            <div className={`mt-0.5 text-sm font-semibold ${noAdds ? 'text-down' : ''}`}>{w.adds.text}</div>
          </div>
          <div className="text-right text-xs text-faint">
            {w.adds.type === 'WAIVERS_TRADITIONAL' ? `${w.adds.waiver_hours ?? 24}h waivers` : w.adds.type?.replace(/_/g, ' ').toLowerCase()}
            {w.adds.as_of && <div>as of {formatAsOf(w.adds.as_of)}</div>}
          </div>
        </Card>
      )}
      {w.drops.length > 0 && (
        <Card className="border-gold/40 p-4">
          <h2 className="mb-2 font-display text-xl font-bold uppercase">Consider dropping</h2>
          <div className="divide-y divide-line/60">
            {w.drops.map((d) => (
              <div key={d.player_id} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center">
                <div className="sm:w-64"><PlayerChip id={d.player_id} name={d.name} byId={byId} onOpen={onOpen} sub={<> · {d.games_this_week} {d.games_this_week === 1 ? 'game' : 'games'} left</>} /></div>
                <ul className="flex-1 space-y-0.5 text-sm text-muted">{d.why.map((y) => <li key={y}>{y}</li>)}</ul>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Card className="overflow-hidden">
        <div className="p-4 pb-2">
          <h2 className="font-display text-xl font-bold uppercase">Best pickups</h2>
          <p className="text-xs text-faint">Rest of season</p>
        </div>
        <div className="divide-y divide-line/60">
          {w.pickups.length === 0 && <p className="px-4 pb-4 text-sm text-muted">No free agent beats your roster right now.</p>}
          {w.pickups.map((x, i) => <WaiverItem key={x.player_id} x={x} w={w} rank={i + 1} byId={byId} onOpen={onOpen} />)}
        </div>
      </Card>

      <Card className="overflow-hidden">
        <div className="p-4 pb-2">
          <h2 className="font-display text-xl font-bold uppercase">Streamers for week {w.week.number}</h2>
          <p className="text-xs text-faint">{range} · {w.week.days_left} days left{w.opponent ? ` · vs ${w.opponent}` : ''}</p>
        </div>
        <div className="divide-y divide-line/60">
          {w.streamers.length === 0 && <p className="px-4 pb-4 text-sm text-muted">{noAdds ? 'No pickups left this week.' : 'No stream is worth it this week.'}</p>}
          {w.streamers.map((x, i) => <WaiverItem key={x.player_id} x={x} w={w} rank={i + 1} byId={byId} onOpen={onOpen} stream />)}
        </div>
      </Card>

      {!w.sentiment_available && <p className="px-1 text-xs text-faint">Add/drop trends unavailable right now.</p>}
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
          <Pill tone={stream ? 'up' : undefined}>{x.games_this_week} {x.games_this_week === 1 ? 'game' : 'games'}</Pill>
          <Pill tone={x.week_gain > 0 ? 'up' : x.week_gain < 0 ? 'down' : undefined}>{gainText(w, x.week_gain)} this week</Pill>
          {!stream && <Pill tone={x.ros_gain > 0 ? 'up' : 'down'}>{x.ros_gain >= 0 ? '+' : ''}{x.ros_gain.toFixed(0)} value</Pill>}
          {trend != null && Math.abs(trend) >= 2 && <Pill tone={trend > 0 ? 'up' : 'down'}>{trend > 0 ? '▲' : '▼'} {s.min_recent!.toFixed(0)} min last 5</Pill>}
          {s.owned != null && <Pill tone={(s.owned_change ?? 0) >= 2 ? 'up' : (s.owned_change ?? 0) <= -3 ? 'down' : undefined}>{s.owned.toFixed(0)}% owned{s.owned_change ? ` (${s.owned_change > 0 ? '+' : ''}${s.owned_change.toFixed(1)})` : ''}</Pill>}
        </div>
        {stream && x.next_game && <NextGame g={x.next_game} points={w.unit === 'fantasy points'} />}
        <ul className="mt-1.5 space-y-0.5 text-xs text-muted">{x.reasons.map((y) => <li key={y}>{y}</li>)}</ul>
      </div>
      <div className="shrink-0 text-xs sm:w-40 sm:text-right">
        <div className="font-bold uppercase tracking-widest text-faint">Drop</div>
        <button onClick={() => onOpen(x.drop.player_id)} className="font-semibold hover:text-accent">{x.drop.name}</button>
        <div className="text-faint">value {x.drop.value.toFixed(0)} · {x.drop.games_this_week} {x.drop.games_this_week === 1 ? 'game' : 'games'}</div>
      </div>
    </div>
  )
}

/** A streamer's next game: date, chance to play, projected fantasy points and stat line. */
function NextGame({ g, points }: { g: NonNullable<WaiverRow['next_game']>; points: boolean }) {
  const fg = g.stats.fga > 0 ? `${((g.stats.fgm / g.stats.fga) * 100).toFixed(0)}% FG` : null
  return (
    <div className="mt-2 rounded-lg bg-white/[0.03] px-2.5 py-1.5 text-xs">
      <span className="font-semibold text-ink">Next game {shortDate(g.date, { weekday: 'short', month: 'short', day: 'numeric' })}</span>
      {g.opp && <span className="text-muted"> <Opponent o={g.opp} /></span>}
      {g.p_play < 0.97 && <span className="text-faint"> · {(g.p_play * 100).toFixed(0)}% to play</span>}
      {points && g.fpts != null && <span className="num font-bold text-up"> · {fmtFp(g.fpts)} FP projected</span>}
      <div className="num mt-0.5 text-muted">
        {DAILY_STATS.map((c) => `${(g.stats[c.k] ?? 0).toFixed(1)} ${c.label}`).join(' · ')}{!points && fg ? ` · ${fg}` : ''}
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
  const act = useCachedFetch(leagueVersion ? `act:${leagueId}:${leagueVersion}` : null, `act:${leagueId}`, (sig) => fetchActivity(leagueId, 'all', sig))
  const [view, setView] = useState<'trades' | 'moves'>('trades')
  const [team, setTeam] = useState<number | 'all'>('all')
  if (!detail.source) {
    return <Card className="p-5 text-sm text-muted"><Link to="/league" className="text-accent">Connect your league</Link> to see its trades and moves.</Card>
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
        <span className="text-xs text-faint">From {platformName(detail.source)} · synced {formatAsOf(detail.source.synced_at)}</span>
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
      {view === 'trades' && <p className="px-1 text-xs text-faint">Winning or losing is based on today's values.</p>}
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
      <span className={`num ${g >= 0 ? 'text-up' : 'text-down'}`} title="What the trade is worth to this team today">
        {g >= 0 ? '+' : '−'}{Math.abs(g).toFixed(1)} {v.unit}
      </span>
      {fp != null && <span className="num text-faint" title="Points scored by the players received, since the trade">· {fmtFp(fp)} FP since</span>}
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
