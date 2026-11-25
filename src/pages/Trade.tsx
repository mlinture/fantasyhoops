import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { CAT_LABEL, type Cat, type Ranked } from '../lib/values'
import { useData, useRankings, useSettings } from '../lib/settings'
import { useLeague, type League } from '../lib/leagueData'
import PlayerCard from '../components/PlayerCard'
import {
  balanceTrade, evaluateTrade, fetchNotifications, fetchSuggestions, fetchTrades, proposeTrade, scoringBody, scoringQuery, tradeAction,
  type BalanceSuggestion, type NotificationRow, type Suggestion, type TeamTradeOutcome, type TradeEvaluation, type TradeItemIn, type TradeRecord,
} from '../lib/api'
import { heatFromPct } from '../lib/colors'
import { Avatar, Card, InjuryTag, PosChips, SectionTitle, Segmented } from '../components/ui'
import FaceValueTrade from '../components/FaceValueTrade'

// Trades are judged by the backend engine (brief §7.1): each team's roster is rebuilt — with forced drops and
// free-agent pickups — and the rest of the season re-projected. Nothing here sums player values.

const label = (k: string) => (k === 'fpts' ? 'Fantasy pts' : CAT_LABEL[k as Cat] ?? k)
const pct = (x: number | null | undefined) => (x == null ? '—' : `${Math.round(x * 100)}%`)
const signed = (x: number, digits = 2) => `${x >= 0 ? '+' : ''}${x.toFixed(digits)}`

export default function Trade() {
  const league = useLeague()
  const { leagues } = useData()
  if (leagues && leagues.length === 0) return <p className="py-20 text-center text-muted">Create a league first (see My Team).</p>
  if (!league) return <p className="py-20 text-center text-muted">Loading league…</p>
  return <TradeView league={league} />
}

type Side = { team: number | null; sends: string[] }

/** The one verdict, from the engine: each team's change in projected weekly wins. The bar, headline and detail all use it. */
function outcome(ev: TradeEvaluation | null, teamA: number | null, teamB: number | null, nameA: string, nameB: string, eachCat: boolean, nCats: number) {
  if (!ev?.valid || teamA == null || teamB == null) return null
  const ta = ev.teams?.[String(teamA)]
  const tb = ev.teams?.[String(teamB)]
  if (!ta || !tb) return null
  const each = ev.scoring_type ? ev.scoring_type !== 'points' && (ev.unit ?? '').startsWith('categories') : eachCat
  const scale = ev.scale ?? (each ? nCats : 100)
  const unit = each ? 'cats / week' : 'pts of win % / week'
  const dA = ta.delta * scale
  const dB = tb.delta * scale
  const you = nameA === 'You'
  const eps = each ? 0.05 : 0.5
  const text = dA > eps && dB > eps ? 'Both teams improve'
    : Math.abs(dA - dB) < eps * 2 ? 'Fair trade'
    : dA > dB ? (you ? 'You win this trade' : `${nameA} wins this trade`)
    : you ? 'You lose this trade' : `${nameB} wins this trade`
  const tone = text === 'Both teams improve' || text === 'Fair trade' ? 'up' : dA > dB ? (you ? 'up' : 'gold') : you ? 'down' : 'gold'
  return { ta, tb, dA, dB, unit, each, text, tone: tone as 'up' | 'down' | 'gold', fullSpan: each ? 1.5 : 15 }
}

function TradeView({ league }: { league: League }) {
  const all = useRankings()
  const byId = useMemo(() => new Map(all.map((r) => [r.player.id, r])), [all])
  const { reloadLeague, league: scoringCfg, mode: valueMode } = useSettings()
  const scoring = useMemo(() => scoringBody(scoringCfg), [scoringCfg])
  const sq = scoringQuery(scoringCfg)
  const { leagueDetail } = useData()
  const scoringType = leagueDetail?.scoring_type ?? 'categories_h2h'
  const eachCat = scoringType !== 'points' && leagueDetail?.matchup_format === 'each_category'
  const nCats = leagueDetail?.settings.categories.length ?? 9
  const me = league.teamIds[league.myTeam]
  const [params] = useSearchParams()

  // Who owns whom (active rosters); anyone else is a free agent.
  const owner = useMemo(() => {
    const m = new Map<string, number>()
    league.rosters.forEach((r, i) => r.forEach((id) => m.set(id, league.teamIds[i])))
    return m
  }, [league])
  const teamName = (t: number | null | undefined) => (t == null ? '' : league.teamNames[league.teamIds.indexOf(t)] ?? '')

  const [a, setA] = useState<Side>(() => ({ team: me, sends: params.get('give')?.split(',').filter((id) => byId.has(id)) ?? [] }))
  const [b, setB] = useState<Side>({ team: null, sends: [] })
  const [refresh, setRefresh] = useState(0)
  const [card, setCard] = useState<string | null>(null)
  // With teams: the engine's season-impact verdict. Players only: face value, no teams (remembered per browser).
  const [mode, setModeState] = useState<'teams' | 'face'>(() => {
    try { return localStorage.getItem('fh.tradeMode') === 'face' ? 'face' : 'teams' } catch { return 'teams' }
  })
  const setMode = (v: 'teams' | 'face') => {
    setModeState(v)
    try { localStorage.setItem('fh.tradeMode', v) } catch { /* storage unavailable */ }
  }

  // Changing "your team" in settings resets the calculator to it.
  useEffect(() => {
    setA({ team: me, sends: [] })
    setB({ team: null, sends: [] })
  }, [me])

  const add = (side: 'a' | 'b', id: string) => {
    const [cur, set, other, setOther] = side === 'a' ? [a, setA, b, setB] as const : [b, setB, a, setA] as const
    if (cur.sends.includes(id)) return set({ ...cur, sends: cur.sends.filter((x) => x !== id) })
    // Like Flock: picking a player who belongs to a team fills in that side's team if it's still open.
    const o = owner.get(id)
    const team = cur.team ?? (o != null && o !== other.team ? o : null)
    set({ team, sends: [...cur.sends, id] })
    if (other.sends.includes(id)) setOther({ ...other, sends: other.sends.filter((x) => x !== id) })
  }
  // Balance suggestions name teams, not sides: add to whichever side that team is on.
  const addFromTeam = (team: number, id: string) => add(a.team === team ? 'a' : 'b', id)

  const hypothetical = [...a.sends.map((id) => [id, a.team] as const), ...b.sends.map((id) => [id, b.team] as const)]
    .filter(([id, t]) => owner.get(id) !== t).map(([id]) => id)

  // A trade needs at least one player going each way (2-for-1 is fine, 1-for-0 isn't).
  const teamsSet = a.team != null && b.team != null && a.team !== b.team
  const ready = teamsSet && a.sends.length > 0 && b.sends.length > 0
  const oneSided = teamsSet && (a.sends.length > 0) !== (b.sends.length > 0)
  const items: TradeItemIn[] = teamsSet ? [
    ...a.sends.map((p) => ({ from_team: a.team!, to_team: b.team!, player_id: Number(p) })),
    ...b.sends.map((p) => ({ from_team: b.team!, to_team: a.team!, player_id: Number(p) })),
  ] : []
  const ev = useEvaluation(league.leagueId, ready ? items : null, scoring, hypothetical.length > 0)
  const nameA = a.team === me ? 'You' : teamName(a.team) || 'Side A'
  const nameB = teamName(b.team) || 'Side B'
  const o = outcome(ev.data, a.team, b.team, nameA, nameB, eachCat, nCats)
  const bal = useBalance(league.leagueId, oneSided || (o && Math.abs(o.dA - o.dB) >= (o.each ? 0.25 : 2.5)) ? items : null, scoring, hypothetical.length > 0)

  const loadSuggestion = (sg: Suggestion) => {
    setA({ team: me, sends: sg.give.map((p) => p.player_id) })
    setB({ team: sg.partner_id, sends: sg.get.map((p) => p.player_id) })
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const panel = (side: 'a' | 'b') => {
    const cur = side === 'a' ? a : b
    const other = side === 'a' ? b : a
    return (
      <SidePanel
        league={league} all={all} byId={byId} owner={owner} me={me}
        side={cur} otherTeam={other.team} picked={[...a.sends, ...b.sends]}
        onTeam={(team) => (side === 'a' ? setA : setB)({ team, sends: cur.sends })}
        onClear={() => (side === 'a' ? setA : setB)({ ...cur, sends: [] })}
        onToggle={(id) => add(side, id)}
      />
    )
  }
  const cardR = card ? byId.get(card) : undefined
  const cardOwner = card ? owner.get(card) : undefined

  return (
    <div className="space-y-4">
      <SectionTitle sub={mode === 'face'
        ? 'Pick any players for either side, no teams needed. Each side is judged at face value (the ranking values you see), with waiver pickups filling the empty spots in uneven trades.'
        : `Pick any players for either side, even ones on other teams or in free agency (they show greyed out). Every number here comes from one model: it re-projects both teams' seasons under ${leagueDetail?.follows_your_scoring ? `your scoring (${scoringType === 'points' ? 'points' : `${nCats} categories`})` : "this league's scoring"}, with forced drops and free-agent pickups.`}>
        Trade calculator
      </SectionTitle>

      <div className="flex flex-wrap items-center gap-3">
        <Segmented value={mode} onChange={setMode}
          options={[{ value: 'teams', label: 'With teams (season impact)' }, { value: 'face', label: 'Players only (face value)' }]} />
      </div>

      {mode === 'face' ? <FaceValueTrade all={all} owner={owner} hasLeague={!!leagueDetail} perGame={valueMode === 'per_game'} /> : <>

      {leagueDetail?.source && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          <span className="rounded bg-[#d00] px-1.5 py-0.5 text-[10px] font-bold text-white">ESPN</span>
          {leagueDetail.source.trade?.deadline
            ? <span>Trade deadline {new Date(leagueDetail.source.trade.deadline).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}{new Date(leagueDetail.source.trade.deadline) < new Date() ? ' (passed)' : ''}</span>
            : <span>No trade deadline</span>}
          {leagueDetail.source.trade?.veto_votes ? <span>· {leagueDetail.source.trade.veto_votes} veto votes overturn a trade</span> : null}
          <span>· trades are made on ESPN; this calculator is for analysis</span>
          <Link to="/team?tab=activity" className="font-semibold text-accent">Past league trades →</Link>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="order-2 lg:order-1">{panel('a')}</div>
        <div className="order-1 space-y-4 lg:order-2">
          <TradeBoard
            a={a} b={b} byId={byId} owner={owner} teamName={teamName} nameA={nameA} nameB={nameB}
            o={o} loading={ev.loading} error={ev.error ?? (ev.data && !ev.data.valid ? ev.data.errors?.join('; ') ?? 'Invalid trade' : null)}
            needTeams={a.team == null || b.team == null} balance={bal}
            emptySide={oneSided ? (a.sends.length === 0 ? nameA : nameB) : null}
            onRemove={(id) => (a.sends.includes(id) ? setA({ ...a, sends: a.sends.filter((x) => x !== id) }) : setB({ ...b, sends: b.sends.filter((x) => x !== id) }))}
            onAddFromTeam={addFromTeam} onOpen={setCard}
            onReset={() => { setA({ team: a.team, sends: [] }); setB({ team: b.team, sends: [] }) }}
          />
        </div>
        <div className="order-3">{panel('b')}</div>
      </div>

      {a.team != null && b.team != null && a.team === b.team ? (
        <Card className="p-5 text-center text-sm text-down">Both sides are the same team. Pick a different team for one side.</Card>
      ) : o && ev.data && (
        <Verdict ev={ev.data} o={o} nameA={nameA} nameB={nameB} />
      )}

      {ev.data?.valid && (hypothetical.length > 0 ? (
        <Card className="p-4 text-sm text-muted">
          What-if trade: {hypothetical.map((id) => byId.get(id)?.player.name ?? id).join(', ')} {hypothetical.length === 1 ? "isn't" : "aren't"} on the team sending them, so this can't be proposed. The verdict assumes each was on that team first.
        </Card>
      ) : a.team === me && !leagueDetail?.source && (
        <ProposeBar
          onPropose={async (message) => {
            await proposeTrade(league.leagueId, me, items, scoring, message)
            setA({ team: me, sends: [] })
            setB({ ...b, sends: [] })
            setRefresh((n) => n + 1)
          }}
          flagged={(ev.data.flags ?? []).length > 0}
        />
      ))}

      <Suggestions leagueId={league.leagueId} team={me} sq={sq} onPick={loadSuggestion} />
      {!leagueDetail?.source && <Inbox league={league} me={me} refresh={refresh} onChange={() => { setRefresh((n) => n + 1); reloadLeague() }} />}
      </>}
      {cardR && mode === 'teams' && (
        <PlayerCard r={cardR} onClose={() => setCard(null)}
          note={[...a.sends, ...b.sends].includes(card!) && ![a.team, b.team].includes(cardOwner ?? null)
            ? `What-if: really on ${cardOwner == null ? 'free agency' : teamName(cardOwner)}.` : undefined} />
      )}
    </div>
  )
}


// ---------------------------------------------------------------- data hooks

function useEvaluation(leagueId: number, items: TradeItemIn[] | null, scoring: ReturnType<typeof scoringBody>, hypothetical: boolean) {
  const key = items ? JSON.stringify([items, scoring, hypothetical]) : null
  const [state, setState] = useState<{ key: string; data: TradeEvaluation | null; error: string | null } | null>(null)
  useEffect(() => {
    if (!key) return
    const ctl = new AbortController()
    const t = setTimeout(() => {
      const [its, sc, hyp] = JSON.parse(key)
      evaluateTrade(leagueId, its, sc, ctl.signal, hyp)
        .then((data) => setState({ key, data, error: null }))
        .catch((e: Error) => {
          if (e.name !== 'AbortError') setState({ key, data: null, error: e.message })
        })
    }, 250) // debounce while picking players
    return () => {
      clearTimeout(t)
      ctl.abort()
    }
  }, [leagueId, key])
  const current = state?.key === key ? state : null
  return { data: current?.data ?? null, error: current?.error ?? null, loading: !!key && !current }
}

// ---------------------------------------------------------------- calculator pieces

function SidePanel({ league, all, byId, owner, me, side, otherTeam, picked, onTeam, onClear, onToggle }: {
  league: League; all: Ranked[]; byId: Map<string, Ranked>; owner: Map<string, number>; me: number
  side: Side; otherTeam: number | null; picked: string[]
  onTeam: (t: number | null) => void; onClear: () => void; onToggle: (id: string) => void
}) {
  const [q, setQ] = useState('')
  const name = (t: number | undefined) => (t == null ? 'Free agent' : league.teamNames[league.teamIds.indexOf(t)])
  const rows = useMemo(() => {
    const query = q.trim().toLowerCase()
    if (query) {
      // Search the whole player pool: this side's players first, everyone else after (greyed out).
      const hits = all.filter((r) => r.player.name.toLowerCase().includes(query))
      return [...hits.filter((r) => owner.get(r.player.id) === side.team), ...hits.filter((r) => owner.get(r.player.id) !== side.team)].slice(0, 40)
    }
    if (side.team == null) return all.slice(0, 60)
    const roster = league.rosters[league.teamIds.indexOf(side.team)] ?? []
    return roster.map((id) => byId.get(id)).filter((r): r is Ranked => !!r).sort((x, y) => y.value - x.value)
  }, [q, all, owner, side.team, league, byId])

  return (
    <Card className="flex max-h-[640px] flex-col p-3">
      <div className="mb-2 flex items-center gap-2">
        <select
          value={side.team ?? ''}
          onChange={(e) => onTeam(e.target.value === '' ? null : Number(e.target.value))}
          className="min-w-0 flex-1 rounded-xl border border-line bg-panel px-3 py-1.5 text-sm font-semibold focus:border-accent focus:outline-none"
          aria-label="Team for this side"
        >
          <option value="" className="bg-panel">Any team</option>
          {league.teamIds.map((t, i) => (
            <option key={t} value={t} disabled={t === otherTeam} className="bg-panel">{league.teamNames[i]}{t === me ? ' (you)' : ''}</option>
          ))}
        </select>
        {side.sends.length > 0 && <button onClick={onClear} className="shrink-0 rounded-lg bg-white/5 px-2 py-1 text-xs font-semibold hover:bg-white/10">Clear</button>}
      </div>
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search any player"
        className="mb-2 rounded-xl border border-line bg-panel px-3 py-1.5 text-sm placeholder:text-faint focus:border-accent focus:outline-none" />
      <div className="scrollbar-none -mx-1 flex-1 divide-y divide-line/50 overflow-y-auto px-1">
        {rows.map((r) => {
          const id = r.player.id
          const on = side.sends.includes(id)
          const elsewhere = picked.includes(id) && !on
          const outside = side.team != null && owner.get(id) !== side.team
          return (
            <button key={id} onClick={() => { onToggle(id); setQ('') }} aria-pressed={on}
              title={outside ? `On ${name(owner.get(id))}: adding makes this a what-if trade` : undefined}
              className={`flex w-full items-center gap-2.5 rounded-lg px-1.5 py-1.5 text-left transition ${on ? 'bg-accent-soft' : 'hover:bg-white/[0.04]'} ${outside && !on ? 'opacity-45 hover:opacity-80' : ''}`}>
              <Avatar player={r.player} size={28} />
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className={`truncate text-sm font-semibold ${on ? 'text-accent' : ''}`}>{r.player.name}</span>
                  <InjuryTag player={r.player} />
                </span>
                <span className="flex items-center gap-1.5 text-[11px] text-muted">
                  <PosChips r={r} /> {r.player.team}
                  {(outside || side.team == null) && <span className="truncate text-faint">· {name(owner.get(id))}</span>}
                </span>
              </span>
              <span className="num w-8 text-right font-display text-base font-bold">{r.value.toFixed(0)}</span>
              <span className={`grid size-5 shrink-0 place-items-center rounded-full border text-[10px] ${on ? 'border-accent bg-accent text-black' : elsewhere ? 'border-line text-faint' : 'border-line'}`}>{on ? '✓' : ''}</span>
            </button>
          )
        })}
        {rows.length === 0 && <p className="py-6 text-center text-sm text-faint">No players match.</p>}
      </div>
    </Card>
  )
}

type Outcome = NonNullable<ReturnType<typeof outcome>>
type Balance = { loading: boolean; list: BalanceSuggestion[] }

function useBalance(leagueId: number, items: TradeItemIn[] | null, scoring: ReturnType<typeof scoringBody>, hypothetical: boolean): Balance {
  const key = items ? JSON.stringify([items, scoring, hypothetical]) : null
  const [state, setState] = useState<{ key: string; list: BalanceSuggestion[] } | null>(null)
  useEffect(() => {
    if (!key) return
    const ctl = new AbortController()
    const t = setTimeout(() => {
      const [its, sc, hyp] = JSON.parse(key)
      balanceTrade(leagueId, its, sc, hyp, ctl.signal)
        .then((r) => setState({ key, list: r.suggestions }))
        .catch((e: Error) => { if (e.name !== 'AbortError') setState({ key, list: [] }) })
    }, 400)
    return () => { clearTimeout(t); ctl.abort() }
  }, [leagueId, key])
  const cur = state?.key === key ? state : null
  return { loading: !!key && !cur, list: key ? cur?.list ?? [] : [] }
}

function TradeBoard({ a, b, byId, owner, teamName, nameA, nameB, o, loading, error, needTeams, balance, emptySide, onRemove, onAddFromTeam, onOpen, onReset }: {
  a: Side; b: Side; byId: Map<string, Ranked>; owner: Map<string, number>; teamName: (t: number | null) => string
  nameA: string; nameB: string; o: Outcome | null; loading: boolean; error: string | null; needTeams: boolean; balance: Balance
  emptySide: string | null
  onRemove: (id: string) => void; onAddFromTeam: (team: number, id: string) => void; onOpen: (id: string) => void; onReset: () => void
}) {
  const any = a.sends.length + b.sends.length > 0
  const headline = needTeams ? 'Pick a team for both sides'
    : !any ? 'Add players'
    : emptySide ? `Add a player from ${emptySide === 'You' ? 'your team' : emptySide}`
    : error ? "Can't evaluate"
    : o ? o.text : 'Projecting…'
  const toneCls = !o ? 'text-faint' : o.tone === 'up' ? 'text-up' : o.tone === 'down' ? 'text-down' : 'text-gold'
  // Bar: who comes out ahead, by how much. Same numbers as the verdict below; full width ≈ 1.5 cats or 15 win-% points.
  const diff = o ? o.dA - o.dB : 0
  const w = o ? Math.min(50, (Math.abs(diff) / o.fullSpan) * 50) : 0
  const barCls = !o ? '' : o.tone === 'up' ? 'bg-up/80' : o.tone === 'down' ? 'bg-down/80' : 'bg-gold/80'

  const card = (id: string, side: Side) => {
    const r = byId.get(id)
    const outside = side.team != null && owner.get(id) !== side.team
    return (
      <div key={id} className="flex items-center gap-1 rounded-xl border border-line/70 bg-white/[0.02] pr-1 transition hover:border-accent/60">
        <button onClick={() => onOpen(id)} className="flex min-w-0 flex-1 items-center gap-2.5 p-2 text-left" title="Show player card">
          {r && <Avatar player={r.player} size={34} />}
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-semibold">{r?.player.name ?? id}</span>
            <span className="flex items-center gap-1.5 text-[11px] text-muted">
              {r && <PosChips r={r} />} {r?.player.team}
              {outside && <span className="rounded bg-gold/15 px-1 text-gold" title={`Really on ${teamName(owner.get(id) ?? null) || 'free agency'}`}>what-if</span>}
            </span>
          </span>
          <span className="num font-display text-lg font-bold">{r?.value.toFixed(0) ?? '—'}</span>
        </button>
        <button onClick={() => onRemove(id)} aria-label={`Remove ${r?.player.name ?? id}`} className="px-1.5 py-2 text-faint hover:text-ink">✕</button>
      </div>
    )
  }

  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <span className="truncate font-display text-lg font-bold uppercase">{nameA}</span>
        <span className={`shrink-0 text-center text-xs font-bold ${toneCls}`} aria-live="polite">{headline}</span>
        <span className="truncate text-right font-display text-lg font-bold uppercase">{nameB}</span>
      </div>
      <div className="relative h-3 overflow-hidden rounded-full bg-white/5" role="img"
        aria-label={o ? `${nameA} ${signed(o.dA)}, ${nameB} ${signed(o.dB)} ${o.unit}` : 'Not evaluated yet'}>
        <div className="absolute inset-y-0 left-1/2 z-10 w-px bg-line" />
        {loading && <div className="absolute inset-0 animate-pulse bg-white/5" />}
        {o && <div className={`absolute inset-y-0 rounded-full ${barCls}`} style={diff >= 0 ? { right: '50%', width: `${w}%`, minWidth: 6 } : { left: '50%', width: `${w}%`, minWidth: 6 }} />}
      </div>
      {o && (
        <div className="num mt-1 flex justify-between text-[11px]">
          <span className={o.dA >= 0 ? 'text-up' : 'text-down'}>{signed(o.dA)} {o.unit}</span>
          <span className={o.dB >= 0 ? 'text-up' : 'text-down'}>{signed(o.dB)} {o.unit}</span>
        </div>
      )}
      {error && any && !needTeams && <p className="mt-2 text-center text-xs text-down">{error}</p>}
      <div className="mt-4 grid grid-cols-2 gap-3">
        <div>
          <div className="mb-1.5 text-[11px] font-bold uppercase tracking-widest text-faint">{nameA} {nameA === 'You' ? 'receive' : 'receives'}</div>
          <div className="space-y-1.5">{b.sends.map((id) => card(id, b))}{b.sends.length === 0 && <Empty />}</div>
        </div>
        <div>
          <div className="mb-1.5 text-[11px] font-bold uppercase tracking-widest text-faint">{nameB} receives</div>
          <div className="space-y-1.5">{a.sends.map((id) => card(id, a))}{a.sends.length === 0 && <Empty />}</div>
        </div>
      </div>
      {emptySide && (
        <p className="mt-3 text-xs text-muted">A trade needs at least one player going each way (2-for-1 is fine; 1-for-0 isn't allowed).</p>
      )}
      {(balance.loading || balance.list.length > 0) && (o || emptySide) && (
        <div className="mt-4 rounded-xl bg-white/[0.03] p-3">
          <div className="mb-2 text-xs text-muted">
            {balance.loading ? (emptySide ? 'Finding players that would complete this trade evenly…' : 'Finding players that would even this out…')
              : emptySide ? `${emptySide === 'You' ? 'You' : emptySide} could send one of these (most even trade first):`
              : `To even it out, ${teamName(balance.list[0].from_team) === teamName(a.team) && nameA === 'You' ? 'you' : teamName(balance.list[0].from_team)} could add one of these:`}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {balance.list.map((sg) => {
              const r = byId.get(sg.player_id)
              return (
                <button key={sg.player_id} onClick={() => onAddFromTeam(sg.from_team, sg.player_id)}
                  title={`After adding: gap ${signed(sg.gap_after)} ${o?.unit ?? ''}`}
                  className="flex items-center gap-1.5 rounded-full border border-line bg-panel py-0.5 pr-2.5 pl-0.5 text-xs font-semibold hover:border-accent">
                  {r ? <Avatar player={r.player} size={22} /> : null} {sg.name}
                  <span className="num text-faint">→ gap {Math.abs(sg.gap_after).toFixed(o?.each ? 2 : 1)}</span>
                </button>
              )
            })}
          </div>
        </div>
      )}
      {any && (
        <div className="mt-3 flex justify-between text-[11px] text-faint">
          <span>Click a player for the card.</span>
          <button onClick={onReset} className="font-semibold hover:text-ink">Reset</button>
        </div>
      )}
    </Card>
  )
}

const Empty = () => <div className="rounded-xl border border-dashed border-line/70 p-3 text-center text-xs text-faint">Pick from the list</div>

function Verdict({ ev, o, nameA, nameB }: { ev: TradeEvaluation; o: Outcome; nameA: string; nameB: string }) {
  const span = Math.max(Math.abs(o.dA), Math.abs(o.dB), o.each ? 0.3 : 3)
  const you = nameA === 'You'
  return (
    <Card className="overflow-hidden">
      <div className="p-5">
        <div className={`text-center font-display text-3xl font-bold uppercase ${o.tone === 'up' ? 'text-up' : o.tone === 'down' ? 'text-down' : 'text-gold'}`}>{o.text}</div>
        <div className="mt-4 grid grid-cols-2 gap-4">
          <GainBar name={nameA} value={o.dA} span={span} unit={o.unit} />
          <GainBar name={nameB} value={o.dB} span={span} unit={o.unit} />
        </div>
        {ev.market && (
          <div className={`mt-4 rounded-xl p-3 text-sm ${ev.market.realistic ? 'bg-up/10 text-up' : 'bg-gold/10 text-gold'}`}>
            <span className="font-bold">{ev.market.realistic ? 'Market check: realistic.' : 'Market check: unlikely to be accepted.'}</span>{' '}
            <span className="text-ink/85">{ev.market.message}</span>
          </div>
        )}
        <ul className="mt-4 space-y-1 text-sm text-muted">
          {ev.summary!.map((s) => <li key={s}>{s}</li>)}
        </ul>
        {(ev.flags ?? []).length > 0 && (
          <div className="mt-3 rounded-xl bg-gold/10 p-3 text-sm text-gold">
            <span className="font-bold">Flagged for review:</span> {ev.flags!.map((f) => f.message).join('; ')}. Flags are advisory; they never veto a trade.
          </div>
        )}
      </div>
      <div className="grid gap-px border-t border-line/60 bg-line/60 md:grid-cols-2">
        <OutcomeDetail o={o.ta} title={you ? 'Your team' : o.ta.name} />
        <OutcomeDetail o={o.tb} title={o.tb.name} />
      </div>
    </Card>
  )
}


function GainBar({ name, value, span, unit }: { name: string; value: number; span: number; unit: string }) {
  const w = Math.min(50, (Math.abs(value) / span) * 50)
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between text-xs">
        <span className="font-semibold">{name}</span>
        <span className={`num font-bold ${value >= 0 ? 'text-up' : 'text-down'}`}>{signed(value)} {unit}</span>
      </div>
      <div className="relative h-3 rounded-full bg-white/5" role="img" aria-label={`${name} ${signed(value)} ${unit}`}>
        <div className="absolute inset-y-0 left-1/2 w-px bg-line" />
        <div className={`absolute inset-y-0 rounded-full ${value >= 0 ? 'bg-up/80' : 'bg-down/80'}`}
          style={value >= 0 ? { left: '50%', width: `${w}%` } : { right: '50%', width: `${w}%` }} />
      </div>
    </div>
  )
}

function OutcomeDetail({ o, title }: { o: TeamTradeOutcome; title: string }) {
  const cats = Object.entries(o.categories).sort((a, b) => (b[1].p_win_after - b[1].p_win_before) - (a[1].p_win_after - a[1].p_win_before))
  return (
    <div className="bg-card p-4">
      <div className="mb-2 flex items-baseline justify-between">
        <h3 className="font-display text-lg font-bold uppercase">{title}</h3>
        <span className="num text-xs text-muted">
          Playoffs {pct(o.playoff_before)} → <span className={(o.playoff_after ?? 0) >= (o.playoff_before ?? 0) ? 'text-up' : 'text-down'}>{pct(o.playoff_after)}</span>
        </span>
      </div>
      <table className="num w-full text-xs">
        <thead>
          <tr className="text-muted"><th className="py-1 text-left font-semibold">Category</th><th className="py-1 text-right font-semibold">Win chance</th><th className="py-1 text-right font-semibold">Change</th></tr>
        </thead>
        <tbody>
          {cats.map(([k, v]) => {
            const d = v.p_win_after - v.p_win_before
            return (
              <tr key={k} className="border-t border-line/40">
                <td className="py-1 font-semibold">{label(k)}{o.punts.includes(k) && <span className="ml-1 text-faint">(punted)</span>}</td>
                <td className="py-1 text-right">
                  <span className={`inline-block min-w-10 rounded px-1 ${heatFromPct(v.p_win_after)}`}>{pct(v.p_win_after)}</span>
                </td>
                <td className={`py-1 text-right font-semibold ${Math.abs(d) < 0.005 ? 'text-faint' : d > 0 ? 'text-up' : 'text-down'}`}>{signed(d * 100, 0)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {(o.forced_drops.length > 0 || o.pickups.length > 0) && (
        <p className="mt-2 text-xs text-muted">
          {o.forced_drops.length > 0 && <>Must drop <b className="text-ink">{o.forced_drops.map((p) => p.name).join(', ')}</b>. </>}
          {o.pickups.filter((p) => p.name.startsWith('Streaming spot')).length > 0 && (
            <>Opens {o.pickups.filter((p) => p.name.startsWith('Streaming spot')).length === 1 ? 'a roster spot' : `${o.pickups.filter((p) => p.name.startsWith('Streaming spot')).length} roster spots`} to stream free agents: <b className="text-ink">{o.pickups.filter((p) => p.name.startsWith('Streaming spot')).map((p) => p.name.replace('Streaming spot ', '')).join(', ')}</b>, within your league's pickup limit. </>
          )}
          {o.pickups.filter((p) => !p.name.startsWith('Streaming spot')).length > 0 && <>Picks up <b className="text-ink">{o.pickups.filter((p) => !p.name.startsWith('Streaming spot')).map((p) => p.name).join(', ')}</b> from free agency.</>}
        </p>
      )}
    </div>
  )
}

function ProposeBar({ onPropose, flagged }: { onPropose: (message: string) => Promise<void>; flagged: boolean }) {
  const [message, setMessage] = useState('')
  const [state, setState] = useState<{ busy: boolean; error: string | null; done: boolean }>({ busy: false, error: null, done: false })
  return (
    <Card className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center">
      <input value={message} onChange={(e) => setMessage(e.target.value)} placeholder="Add a note (optional)" maxLength={500}
        className="flex-1 rounded-xl border border-line bg-panel px-3.5 py-2 text-sm placeholder:text-faint focus:border-accent focus:outline-none" />
      <button
        disabled={state.busy}
        onClick={async () => {
          setState({ busy: true, error: null, done: false })
          try {
            await onPropose(message)
            setMessage('')
            setState({ busy: false, error: null, done: true })
          } catch (e) {
            setState({ busy: false, error: (e as Error).message, done: false })
          }
        }}
        className="rounded-xl bg-accent px-5 py-2 text-sm font-bold text-black disabled:opacity-50"
      >
        {state.busy ? 'Sending…' : 'Propose trade'}
      </button>
      {flagged && <span className="text-xs text-gold">Flagged: it will go to review if accepted.</span>}
      {state.error && <span className="text-xs text-down">{state.error}</span>}
      {state.done && <span className="text-xs text-up">Offer sent. It's in your trades below.</span>}
    </Card>
  )
}

// ---------------------------------------------------------------- suggestions & inbox

function Suggestions({ leagueId, team, sq, onPick }: { leagueId: number; team: number; sq: string; onPick: (s: Suggestion) => void }) {
  const [state, setState] = useState<{ key: string; list: Suggestion[] | null; unit: string; error: string | null } | null>(null)
  const key = `${leagueId}:${team}:${sq}`
  useEffect(() => {
    const ctl = new AbortController()
    fetchSuggestions(leagueId, team, sq, ctl.signal)
      .then((r) => setState({ key, list: r.suggestions, unit: r.unit, error: null }))
      .catch((e: Error) => {
        if (e.name !== 'AbortError') setState({ key, list: null, unit: '', error: e.message })
      })
    return () => ctl.abort()
  }, [leagueId, team, sq, key])
  const cur = state?.key === key ? state : null
  return (
    <Card className="p-4">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">Trades worth offering</h2>
        <span className="text-xs text-faint">they help you, and the other manager gets fair market value · {cur?.unit || 'categories per week'}</span>
      </div>
      {!cur ? (
        <p className="text-sm text-muted" aria-busy="true">Searching 1-for-1, 2-for-1 and 2-for-2 trades with every team…</p>
      ) : cur.error ? (
        <p className="text-sm text-down">{cur.error}</p>
      ) : cur.list!.length === 0 ? (
        <p className="text-sm text-muted">No trade found right now that helps you and that the other manager would likely accept.</p>
      ) : (
        <div className="divide-y divide-line/60">
          {cur.list!.map((sg, i) => (
            <button key={i} onClick={() => onPick(sg)} className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 py-2.5 text-left hover:bg-white/[0.03]">
              <span className="w-32 shrink-0 truncate text-sm font-semibold">{sg.partner}</span>
              <span className="min-w-0 flex-1 text-sm">
                <span className="text-down">{sg.give.map((p) => p.name).join(' + ')}</span>
                <span className="text-faint"> for </span>
                <span className="text-up">{sg.get.map((p) => p.name).join(' + ')}</span>
              </span>
              <span className="num text-xs text-muted">you <b className="text-up">{signed(sg.gain_me, cur.unit.startsWith('categories') ? 2 : 1)}</b> · them <b className={sg.gain_them >= 0 ? 'text-up' : 'text-down'}>{signed(sg.gain_them, cur.unit.startsWith('categories') ? 2 : 1)}</b></span>
            </button>
          ))}
        </div>
      )}
    </Card>
  )
}

const STATUS_STYLE: Record<string, string> = {
  PROPOSED: 'bg-accent-soft text-accent', ACCEPTED: 'bg-gold/15 text-gold', PROCESSED: 'bg-up/15 text-up',
  REJECTED: 'bg-white/5 text-muted', CANCELLED: 'bg-white/5 text-muted', EXPIRED: 'bg-white/5 text-muted',
  VETOED: 'bg-down/15 text-down', INVALIDATED: 'bg-down/15 text-down',
}

function Inbox({ league, me, refresh, onChange }: { league: League; me: number; refresh: number; onChange: () => void }) {
  const [trades, setTrades] = useState<TradeRecord[] | null>(null)
  const [notes, setNotes] = useState<NotificationRow[]>([])
  const [error, setError] = useState<string | null>(null)
  const { leagueDetail } = useData()
  const commissioner = (leagueDetail?.settings as { commissioner_team_id?: number | null } | undefined)?.commissioner_team_id
  useEffect(() => {
    const ctl = new AbortController()
    fetchTrades(league.leagueId, me, ctl.signal).then(setTrades).catch(() => setTrades([]))
    fetchNotifications(league.leagueId, me, ctl.signal).then(setNotes).catch(() => setNotes([]))
    return () => ctl.abort()
  }, [league.leagueId, me, refresh])
  const name = (t: number) => league.teamNames[league.teamIds.indexOf(t)] ?? `Team ${t}`
  const act = async (id: number, action: 'accept' | 'reject' | 'cancel' | 'approve' | 'veto') => {
    setError(null)
    try {
      await tradeAction(id, action, me)
      onChange()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return (
    <Card className="p-4">
      <h2 className="mb-2 font-display text-xl font-bold uppercase">Your trades</h2>
      {error && <p className="mb-2 rounded-lg bg-down/10 p-2 text-sm text-down">{error}</p>}
      {!trades ? <p className="text-sm text-muted">Loading…</p> : trades.length === 0 ? (
        <p className="text-sm text-muted">No trades yet. Proposals you send or receive show up here.</p>
      ) : (
        <div className="divide-y divide-line/60">
          {trades.map((t) => {
            const incoming = t.counterparty_team_id === me
            const other = incoming ? t.proposer_team_id : t.counterparty_team_id
            const gave = t.items.filter((i) => i.from_team === me).map((i) => i.name).join(' + ')
            const got = t.items.filter((i) => i.to_team === me).map((i) => i.name).join(' + ')
            return (
              <div key={t.trade_id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 py-3">
                <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${STATUS_STYLE[t.status] ?? ''}`}>{t.status}</span>
                <span className="min-w-0 flex-1 text-sm">
                  <span className="text-muted">{incoming ? 'From' : 'To'} {name(other)}: </span>
                  you give <b>{gave || 'nothing'}</b>, get <b>{got || 'nothing'}</b>
                  {t.flags.length > 0 && <span className="ml-1 text-xs text-gold">· flagged</span>}
                </span>
                <span className="flex gap-1.5">
                  {t.status === 'PROPOSED' && incoming && <>
                    <SmallButton onClick={() => act(t.trade_id, 'accept')} primary>Accept</SmallButton>
                    <SmallButton onClick={() => act(t.trade_id, 'reject')}>Reject</SmallButton>
                  </>}
                  {t.status === 'PROPOSED' && !incoming && <SmallButton onClick={() => act(t.trade_id, 'cancel')}>Withdraw</SmallButton>}
                  {t.status === 'ACCEPTED' && commissioner === me && <>
                    <SmallButton onClick={() => act(t.trade_id, 'approve')} primary>Approve</SmallButton>
                    <SmallButton onClick={() => act(t.trade_id, 'veto')}>Veto</SmallButton>
                  </>}
                </span>
                {t.status === 'ACCEPTED' && t.review_ends_at && (
                  <span className="w-full text-xs text-faint">In review until {new Date(t.review_ends_at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</span>
                )}
              </div>
            )
          })}
        </div>
      )}
      {notes.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-semibold text-muted">Notifications ({notes.filter((n) => !n.read).length} new)</summary>
          <ul className="mt-2 space-y-1 text-xs text-muted">
            {notes.slice(0, 15).map((n) => <li key={n.id}>{new Date(n.created_at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })} · {n.message}</li>)}
          </ul>
        </details>
      )}
    </Card>
  )
}

function SmallButton({ children, onClick, primary }: { children: React.ReactNode; onClick: () => void; primary?: boolean }) {
  return (
    <button onClick={onClick} className={`rounded-lg px-3 py-1 text-xs font-bold ${primary ? 'bg-accent text-black' : 'border border-line text-muted hover:text-ink'}`}>
      {children}
    </button>
  )
}
