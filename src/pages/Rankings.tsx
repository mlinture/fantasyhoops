import { RosterControls, arrange, useRosterView } from '../components/RosterControls'
import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { VALUE_SOURCES, catDisplay, type Cat, type Ranked } from '../lib/values'
import { useData, useRankings, useSettings } from '../lib/settings'
import { Avatar, Card, Change, HeatCell, HeatLegend, InjuryTag, PosChips, Segmented, SectionTitle, Sparkline } from '../components/ui'
import type { Pos } from '../lib/players'
import { CAT_LABEL, leagueLabel } from '../lib/league'
import { POS_DOT, heatFromZ } from '../lib/colors'
import { fmtFp } from '../lib/format'
import type { Mover } from '../lib/api'
import { useMovers } from './Movers'

type StatView = 'projected' | 'season'

const POSITIONS: ('ALL' | Pos)[] = ['ALL', 'PG', 'SG', 'SF', 'PF', 'C']

export function FormatControls() {
  const { format, league, mode, setFormat, setMode } = useSettings()
  return (
    <div className="flex flex-wrap gap-2">
      <Segmented value={format} onChange={setFormat} options={[{ value: 'dynasty', label: 'Dynasty' }, { value: 'redraft', label: 'Redraft' }]} />
      <Segmented value={mode} onChange={setMode} options={[{ value: 'per_game', label: 'Per game' }, { value: 'total', label: 'Rest of season' }]} />
      <Link
        to="/league"
        className="inline-flex items-center gap-2 rounded-xl border border-line bg-panel px-3.5 text-sm font-semibold hover:border-accent"
        title="Change league scoring"
      >
        {league.source !== 'manual' && <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] font-bold uppercase">{league.source}</span>}
        <span className="py-2">{leagueLabel(league)}</span>
        <span className="text-muted">⚙</span>
      </Link>
    </div>
  )
}

export default function Rankings() {
  const { format, league, valueSource, mode } = useSettings()
  const { scoring } = league
  const [pos, setPos] = useState<'ALL' | Pos>('ALL')
  const [q, setQ] = useState('')
  const [statView, setStatView] = useState<StatView>('projected')
  const all = useRankings()
  // Ownership in your league: who has each player, and the free agents.
  const { leagueDetail } = useData()
  const { myTeamId } = useSettings()
  const owner = useMemo(() => {
    const m = new Map<string, { id: number; name: string }>()
    for (const t of leagueDetail?.teams ?? []) for (const e of t.roster) m.set(e.player_id, { id: t.team_id, name: t.abbrev || t.name })
    return m
  }, [leagueDetail])
  const [avail, setAvail] = useState<'all' | 'free' | 'mine'>('all')
  const sourceLabel = VALUE_SOURCES.find((s) => s.id === valueSource)?.label

  const rows = useMemo(
    () =>
      all.filter(
        (r) => (pos === 'ALL' || r.player.pos.includes(pos)) && r.player.name.toLowerCase().includes(q.trim().toLowerCase())
          && (avail === 'all' || (avail === 'free' ? !owner.has(r.player.id) : owner.get(r.player.id)?.id === myTeamId)),
      ),
    [all, pos, q, avail, owner, myTeamId],
  )

  const movers = useMovers(4, 3).data

  // Sort and group (D69): tiers by value is the default; any other sort or grouping replaces the tier headers.
  const cats = useMemo(() => (scoring === 'cats' ? league.cats : []), [scoring, league.cats])
  const [view, setView] = useRosterView(scoring === 'points', cats, 'fh.rankingsView', { sort: 'value', group: 'tier' })
  const groups = useMemo(
    () => arrange(rows.map((r) => ({ player_id: r.player.id, r })), view, cats)
      .map((g) => ({ label: g.label, items: g.items.map((x) => x.r!) })),
    [rows, view, cats],
  )

  return (
    <div>
      <SectionTitle sub={`${scoring === 'cats' ? `${league.cats.length} categories` : 'Points'} · ${mode === 'total' ? 'rest of season' : 'per game'}${mode === 'total' ? '' : ` · ${sourceLabel}`}`}>
        {format === 'dynasty' ? 'Dynasty' : 'Redraft'} Rankings
      </SectionTitle>

      <FormatControls />

      <div className="mt-5 grid gap-3 sm:grid-cols-2">
        <MoverCard title={`Risers · ${movers?.weeks ?? 4} wk`} items={movers?.risers ?? []} />
        <MoverCard title={`Fallers · ${movers?.weeks ?? 4} wk`} items={movers?.fallers ?? []} />
      </div>

      <div className="sticky top-14 z-20 -mx-4 mt-6 border-b border-line/60 bg-bg/90 px-4 py-3 backdrop-blur-lg">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="grid grid-cols-6 gap-1 sm:flex sm:flex-wrap sm:gap-1.5">
            {POSITIONS.map((p) => (
              <button
                key={p}
                onClick={() => setPos(p)}
                className={`shrink-0 rounded-full border px-0 py-1 text-xs font-semibold transition sm:px-3.5 sm:text-sm ${
                  pos === p ? 'border-accent bg-accent-soft text-accent' : 'border-line text-muted hover:text-ink'
                }`}
              >
                {p !== 'ALL' && <span className={`mr-1.5 inline-block size-1.5 rounded-full align-middle ${POS_DOT[p]}`} />}
                {p}
              </button>
            ))}
          </div>
          {leagueDetail && (
            <Segmented value={avail} onChange={setAvail}
              options={[{ value: 'all', label: 'All' }, { value: 'free', label: 'Free agents' }, { value: 'mine', label: 'My team' }]} />
          )}
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search players…"
            className="w-full rounded-xl border border-line bg-panel px-3.5 py-2 text-sm placeholder:text-faint focus:border-accent focus:outline-none sm:w-60"
          />
        </div>
      </div>

      <div className="mt-3">
        <RosterControls view={view} onChange={setView} points={scoring === 'points'} cats={cats} tiers />
      </div>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <span>
          {scoring === 'points' ? 'This season: GP · MIN · FP/G · projected FP/G' : 'This season: GP · MIN · PTS/REB/AST'}
        </span>
        {scoring === 'cats' && (
          <span className="hidden items-center gap-2 lg:flex">
            Stat cells
            <Segmented value={statView} onChange={setStatView} options={[{ value: 'projected', label: 'Projected' }, { value: 'season', label: 'This season' }]} />
          </span>
        )}
      </div>

      <div className="mt-4 space-y-5">
        {groups.map((g) => (
          <section key={g.label || 'all'}>
            {g.label && (
              <div className="mb-2 flex items-center gap-3">
                <span className="font-display text-sm font-bold uppercase tracking-[0.2em] text-accent">{g.label}</span>
                {view.group !== 'tier' && <span className="text-xs text-faint">{g.items.length}</span>}
                <span className="h-px flex-1 bg-gradient-to-r from-line to-transparent" />
              </div>
            )}
            <Card className="divide-y divide-line/60 overflow-hidden">
              {g.items.map((r) => (
                <Row key={r.player.id} r={r} cats={scoring === 'cats' ? league.cats : null} statView={statView}
                  owner={leagueDetail ? owner.get(r.player.id) ?? null : undefined} mine={owner.get(r.player.id)?.id === myTeamId} />
              ))}
            </Card>
          </section>
        ))}
        {groups.length === 0 && <p className="py-10 text-center text-muted">No players match.</p>}
        {scoring === 'cats' && groups.length > 0 && <HeatLegend className="hidden lg:flex" />}
      </div>
    </div>
  )
}

function seasonCell(season: NonNullable<Ranked['season']>, c: Cat): string {
  if (c === 'fgp' || c === 'ftp') return season[c] == null ? '—' : ((season[c] as number) * 100).toFixed(1)
  if (c === 'ato') return (season.ast / Math.max(season.tov, 0.5)).toFixed(2)
  if (c === 'fgm' || c === 'ftm') return (season[c] ?? 0).toFixed(1)
  return (season[c as 'pts'] as number).toFixed(1)
}

function Row({ r, cats, statView, owner, mine }: {
  r: Ranked; cats: Cat[] | null; statView: StatView; owner?: { id: number; name: string } | null; mine?: boolean
}) {
  const nav = useNavigate()
  const p = r.player
  const sz = r.season
  const showSeason = statView === 'season' && !!sz
  return (
    <button onClick={() => nav(`/player/${p.id}`)} className="flex w-full items-center gap-2 px-2.5 py-2.5 text-left transition hover:bg-white/[0.03] sm:gap-3 sm:px-4">
      <div className="num w-6 shrink-0 text-center font-display text-lg font-bold text-faint sm:w-7 sm:text-xl">{r.rank}</div>
      <Avatar player={p} size={40} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate font-semibold">{p.name}</span>
          <InjuryTag player={p} />
          {owner !== undefined && (
            <span title={owner ? `On ${owner.name} in your league` : 'Free agent in your league'}
              className={`hidden shrink-0 rounded px-1.5 py-px text-[10px] font-bold sm:inline ${mine ? 'bg-accent-soft text-accent' : owner ? 'bg-white/5 text-faint' : 'bg-up/15 text-up'}`}>
              {mine ? 'YOURS' : owner ? owner.name : 'FA'}
            </span>
          )}
        </div>
        <div className="num flex items-center gap-1.5 text-xs text-muted">
          <PosChips r={r} />
          {/* Phones: who owns him sits here, so the name gets the full width */}
          {owner !== undefined && (
            <span className={`shrink-0 rounded px-1 text-[10px] font-bold sm:hidden ${mine ? 'bg-accent-soft text-accent' : owner ? 'bg-white/5 text-faint' : 'bg-up/15 text-up'}`}>
              {mine ? 'YOURS' : owner ? owner.name : 'FA'}
            </span>
          )}
          <span className="truncate">
            {/* Phones: just the one number that matters most (the team logo is on the photo) */}
            <span className="sm:hidden">
              {!cats && <><b className="text-ink/80">{fmtFp(r.fpts)}</b> FP/G</>}
              {cats && (sz ? `${sz.pts}/${sz.reb}/${sz.ast}` : p.team)}
            </span>
            <span className="hidden sm:inline">{p.team}{p.age != null && ` · ${p.age}y`}</span>
            <span className="hidden sm:inline">
              {' · '}
              {sz ? `${sz.gp} GP · ${sz.min} min` : 'no games yet'}
              {!cats && sz && <> · <b className="text-ink/80">{fmtFp(sz.fpts)}</b> FP/G</>}
              {!cats && <> · proj <b className="text-ink/80">{fmtFp(r.fpts)}</b></>}
              {cats && sz && ` · ${sz.pts} / ${sz.reb} / ${sz.ast}`}
            </span>
          </span>
        </div>
      </div>
      {cats && (
        // Per-category heat cells, shaded by how the player compares with the pool: projected (what the value is
        // built from) or this season's real averages.
        <div className="hidden shrink-0 gap-1 lg:flex">
          {cats.map((c) => (
            <HeatCell
              key={c}
              label={CAT_LABEL[c]}
              value={showSeason ? seasonCell(sz!, c) : catDisplay(p, c)}
              cls={heatFromZ(showSeason ? sz!.z?.[c] ?? 0 : r.catZ[c])}
              className="w-11"
            />
          ))}
        </div>
      )}
      <div className={`hidden sm:block ${cats ? 'lg:hidden' : ''}`}>
        <Sparkline data={r.trend} />
      </div>
      <div className="w-16 shrink-0 text-right" title="Value, 12–100">
        <div className="num font-display text-2xl font-bold leading-none">{r.value.toFixed(1)}</div>
        <Change value={r.change} className="text-[11px]" />
      </div>
    </button>
  )
}

function MoverCard({ title, items }: { title: string; items: Mover[] }) {
  const nav = useNavigate()
  const all = useRankings()
  const trend = useMemo(() => new Map(all.map((r) => [r.player.id, r.trend])), [all])
  return (
    <Card className="p-4">
      <div className="mb-3 flex items-baseline justify-between">
        <span className="text-xs font-bold uppercase tracking-widest text-muted">{title}</span>
        <Link to="/movers" className="text-xs font-semibold text-accent hover:underline">See all, with reasons →</Link>
      </div>
      <div className="space-y-2.5">
        {items.map((m) => (
          <button key={m.player.id} onClick={() => nav(`/player/${m.player.id}`)} className="flex w-full items-center gap-3 text-left" title={m.reasons.map((r) => r.text).join('\n')}>
            <Avatar player={m.player} size={30} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-semibold">{m.player.name}</span>
              <span className="block truncate text-[11px] text-faint">{(m.reasons.find((r) => r.good === m.change > 0) ?? m.reasons[0])?.text}</span>
            </span>
            {trend.get(m.player.id) && <Sparkline data={trend.get(m.player.id)!} width={56} height={20} />}
            <Change value={m.change} className="w-14 text-right text-sm" />
          </button>
        ))}
        {items.length === 0 && <p className="text-sm text-faint">No value history yet.</p>}
      </div>
    </Card>
  )
}
