import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { fetchMovers, moversUrl, type Mover, type MoversResponse } from '../lib/api'
import { useData, useSettings } from '../lib/settings'
import { VALUE_SOURCES } from '../lib/values'
import { Avatar, Card, Change, InjuryTag, Segmented, SectionTitle } from '../components/ui'
import { FormatControls } from './Rankings'

type Avail = 'all' | 'free' | 'mine' | 'league'
const WINDOWS = [1, 2, 4, 8]

/** Movers over a window under the caller's settings (fetched once, filtered here). */
export function useMovers(weeks: number, limit: number) {
  const { format, league, valueSource, mode, leagueId } = useSettings()
  const url = moversUrl(format, league, valueSource, mode, weeks, limit, leagueId)
  const [state, setState] = useState<{ data: MoversResponse | null; error: string | null; loading: boolean }>({ data: null, error: null, loading: true })
  useEffect(() => {
    const ctl = new AbortController()
    setState((s) => ({ ...s, loading: true }))
    fetchMovers(url, ctl.signal)
      .then((data) => setState({ data, error: null, loading: false }))
      .catch((e: Error) => e.name !== 'AbortError' && setState((s) => ({ ...s, error: e.message, loading: false })))
    return () => ctl.abort()
  }, [url])
  return state
}

function since(d?: string) {
  return d ? new Date(d + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : ''
}

export default function Movers() {
  const [params, setParams] = useSearchParams()
  const weeks = Number(params.get('weeks')) || 4
  const [avail, setAvail] = useState<Avail>('all')
  const { valueSource, mode, myTeamId } = useSettings()
  const { leagueDetail } = useData()
  const { data, error, loading } = useMovers(weeks, 100)
  const teamName = useMemo(() => new Map((leagueDetail?.teams ?? []).map((t) => [t.team_id, t.abbrev || t.name])), [leagueDetail])

  const keep = (m: Mover) =>
    avail === 'all' || (avail === 'free' ? m.ownerTeamId == null : avail === 'mine' ? m.ownerTeamId === myTeamId : m.ownerTeamId != null)
  const risers = (data?.risers ?? []).filter(keep).slice(0, 15)
  const fallers = (data?.fallers ?? []).filter(keep).slice(0, 15)
  const available = data?.available_weeks ?? []
  const sourceLabel = VALUE_SOURCES.find((s) => s.id === valueSource)?.label

  return (
    <div>
      <SectionTitle sub={<>Biggest value changes {data?.since ? `since ${since(data.since)}` : ''} under your scoring · {mode === 'total' ? 'rest-of-season values' : `${sourceLabel} per-game values`} · players ranked inside the top {data?.pool ?? 200} then or now</>}>
        Risers &amp; Fallers
      </SectionTitle>
      <FormatControls />

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Segmented
          value={String(data?.weeks ?? weeks)}
          onChange={(v) => setParams({ weeks: v }, { replace: true })}
          options={WINDOWS.filter((w) => !available.length || available.includes(w) || w === data?.weeks).map((w) => ({ value: String(w), label: `${w} wk` }))}
        />
        {leagueDetail && (
          <Segmented value={avail} onChange={setAvail}
            options={[{ value: 'all', label: 'All' }, { value: 'free', label: 'Free agents' }, { value: 'mine', label: 'My team' }, { value: 'league', label: 'Rostered' }]} />
        )}
        {loading && <span className="text-xs text-faint">Updating…</span>}
      </div>

      {error && <p className="mt-6 text-down">{error}</p>}
      {data?.note && <p className="mt-6 text-muted">{data.note}</p>}

      <div className="mt-5 grid gap-4 lg:grid-cols-2">
        <MoverList title="Risers" items={risers} teamName={teamName} myTeamId={myTeamId} empty={data ? 'No risers match.' : 'Loading…'} />
        <MoverList title="Fallers" items={fallers} teamName={teamName} myTeamId={myTeamId} empty={data ? 'No fallers match.' : 'Loading…'} />
      </div>

      <p className="mt-5 text-xs text-faint">
        “Then” is the model's projection made with only the games played before {since(data?.since) || 'the start of the window'}, valued
        under today's settings, so a move is the model changing its mind about the player, not a change in scoring. Reasons come
        from comparing the two projections (minutes, the stats that moved the value, injury status, expected games) and from what
        actually happened in the window.
      </p>
    </div>
  )
}

function MoverList({ title, items, teamName, myTeamId, empty }: {
  title: string; items: Mover[]; teamName: Map<number, string>; myTeamId: number | null; empty: string
}) {
  return (
    <section>
      <h2 className={`mb-2 font-display text-xl font-bold uppercase ${title === 'Risers' ? 'text-up' : 'text-down'}`}>{title}</h2>
      <Card className="divide-y divide-line/60 overflow-hidden">
        {items.map((m) => <MoverRow key={m.player.id} m={m} owner={m.ownerTeamId != null ? teamName.get(m.ownerTeamId) : undefined} mine={m.ownerTeamId === myTeamId} free={m.ownerTeamId === null} />)}
        {items.length === 0 && <p className="px-4 py-6 text-center text-sm text-muted">{empty}</p>}
      </Card>
    </section>
  )
}

function MoverRow({ m, owner, mine, free }: { m: Mover; owner?: string; mine: boolean; free: boolean }) {
  const p = m.player
  return (
    <Link to={`/player/${p.id}`} className={`block px-3 py-3 transition hover:bg-white/[0.03] sm:px-4 ${mine ? 'bg-accent-soft' : ''}`}>
      <div className="flex items-center gap-3">
        <Avatar player={p} size={40} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate font-semibold">{p.name}</span>
            <InjuryTag player={p} />
            {owner && <span className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-bold ${mine ? 'bg-accent text-white' : 'bg-white/10 text-muted'}`}>{owner}</span>}
            {free && <span className="shrink-0 rounded bg-up/15 px-1.5 py-0.5 text-[10px] font-bold text-up">FA</span>}
          </div>
          <div className="num text-xs text-faint">{p.pos.join('/')} · {p.team} · rank #{m.rank_then} → <b className="text-ink">#{m.rank}</b></div>
        </div>
        <div className="text-right">
          <div className="num text-xs text-faint">{m.value_then.toFixed(1)} → <b className="text-ink">{m.value.toFixed(1)}</b></div>
          <Change value={m.change} className="text-base font-bold" />
        </div>
      </div>
      {m.reasons.length > 0 && (
        <ul className="mt-2 space-y-0.5 pl-[52px] text-xs">
          {m.reasons.map((r, i) => (
            <li key={i} className="flex gap-1.5">
              <span className={r.good ? 'text-up' : 'text-down'}>{r.good ? '▲' : '▼'}</span>
              <span className="text-muted">{r.text}</span>
            </li>
          ))}
        </ul>
      )}
    </Link>
  )
}
