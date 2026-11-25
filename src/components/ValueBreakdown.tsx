import { useEffect, useState } from 'react'
import { breakdownUrl, fetchBreakdown, type StatLine, type ValueBreakdown as VB } from '../lib/api'
import { useSettings } from '../lib/settings'
import { CAT_LABEL, type Cat } from '../lib/values'
import { PTS_LABEL, type PtsStat } from '../lib/league'
import { Card } from './ui'

const f = (x: number | null | undefined, d = 1) => (x == null ? '—' : x.toFixed(d))
const pct = (x: number | null | undefined, d = 0) => (x == null ? '—' : `${(x * 100).toFixed(d)}%`)
const sgn = (x: number, d = 2) => `${x >= 0 ? '+' : '−'}${Math.abs(x).toFixed(d)}`

/** Step-by-step: box scores → projection → per-game score → availability → 12–100 value, under your settings. */
export default function ValueBreakdown({ playerId }: { playerId: string }) {
  const { format, league, valueSource, mode } = useSettings()
  const url = breakdownUrl(playerId, format, league, valueSource, mode)
  const [state, setState] = useState<{ url: string; data: VB | null; error: string | null } | null>(null)
  useEffect(() => {
    const ctl = new AbortController()
    fetchBreakdown(url, ctl.signal)
      .then((data) => setState({ url, data, error: null }))
      .catch((e: Error) => e.name !== 'AbortError' && setState({ url, data: null, error: e.message }))
    return () => ctl.abort()
  }, [url])
  const cur = state?.url === url ? state : null

  return (
    <Card className="p-5">
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">How this value is calculated</h2>
        {cur?.data && (
          <span className="text-xs text-faint">
            {cur.data.settings.format === 'dynasty' ? 'Dynasty' : 'Redraft'} · {cur.data.settings.mode === 'total' ? 'Rest of season' : 'Per game'} ·{' '}
            {cur.data.settings.scoring === 'points' ? 'your points scoring' : `${cur.data.settings.cats.length} categories`} · {cur.data.settings.source_label} values
          </span>
        )}
      </div>
      {!cur ? (
        <p className="text-sm text-muted" aria-busy="true">Working it out…</p>
      ) : cur.error || !cur.data ? (
        <p className="text-sm text-down">{cur.error}</p>
      ) : (
        <Steps b={cur.data} />
      )}
    </Card>
  )
}

function Steps({ b }: { b: VB }) {
  const points = b.settings.scoring === 'points'
  const total = b.settings.mode === 'total'
  const dyn = b.settings.format === 'dynasty'
  const scale = total ? b.total.scale : b.per_game_scale
  let n = 0
  return (
    <ol className="mt-3 space-y-5">
      <Step n={++n} title="The stats it starts from">
        <StatsTable b={b} points={points} />
        <p className="mt-2 text-xs text-muted">
          {b.inputs.blend.has_prior ? (
            <>
              The projection blends this season with last season. This season counts more with more minutes played: after{' '}
              {b.inputs.blend.season_minutes.toFixed(0)} minutes it's {pct(b.inputs.blend.weight_season.pts)} of the per-minute scoring rate
              ({pct(b.inputs.blend.weight_season.reb)} for rebounds, {pct(b.inputs.blend.weight_season.stl)} for steals, which settle down slower),
              and {pct(b.inputs.blend.weight_season.min)} for minutes.
            </>
          ) : (
            <>No previous season to lean on, so this season is blended with a league-average rookie baseline instead.</>
          )}{' '}
          Then the last {b.inputs.blend.recent_games} games get {pct(b.inputs.blend.recent_weight)} of the say ({pct(b.inputs.blend.recent_weight_minutes)} for minutes, which follow role changes faster).
          Projected stats = projected per-minute rates × projected minutes. These weights were tuned on last season's data (see BACKTEST.md).
        </p>
        <RoleSignals b={b} />
      </Step>

      <Step n={++n} title={points ? 'Fantasy points per game (your scoring)' : 'Category score per game'}>
        {points ? <PointsParts b={b} /> : <CatParts b={b} />}
        <p className="mt-2 text-xs text-muted">
          Replacement level (the {b.score.pool_size + 1}th-best player, roughly the best one left on waivers):{' '}
          <b className="text-ink">{f(b.score.replacement_per_game, 2)}</b>. That's{' '}
          <b className="text-ink">{sgn(b.score.per_game_score - b.score.replacement_per_game)}</b> above it per game.
        </p>
      </Step>

      {total ? (
        <Step n={++n} title="Expected games played (rest of season)">
          <Availability b={b} total />
          <Formula>
            {f(b.score.per_game_score, 2)} per game × {f(b.total.expected_games)} games = <b>{f(b.total.total_score, 1)}</b>
            {' '}(replacement level: {f(b.total.replacement_total, 1)}, so {sgn(b.total.vorp_total, 1)} above it)
          </Formula>
        </Step>
      ) : (
        <Step n={++n} title={`Availability (${b.settings.source_label} values)`}>
          <Availability b={b} total={false} />
          <Formula>
            {f(b.score.per_game_score, 2)} × {f(b.availability.multiplier, 3)} = <b>{f(b.availability.adjusted_score, 2)}</b>
            {b.score.per_game_score < 0 && <span className="text-muted"> (below-average scores lose the same share: × (2 − {f(b.availability.multiplier, 3)}))</span>}
          </Formula>
        </Step>
      )}

      <Step n={++n} title="Scaled to 12–100">
        <p className="text-sm text-muted">
          Every ranked player's {total ? 'rest-of-season total' : 'adjusted score'} is stretched so the lowest is 12 and the best is 100.
        </p>
        <Formula>
          12 + 88 × ({f(scale.score, 2)} − {f(scale.pool_low, 2)}) ÷ ({f(scale.pool_high, 2)} − {f(scale.pool_low, 2)}) = <b>{f(scale.scaled, 1)}</b>
        </Formula>
        {total && <p className="mt-1 text-xs text-faint">(Totals are measured from the lowest ranked player's total, {f(b.total.floor, 1)}, so they start at zero.)</p>}
        {dyn && scale.age_mult != null && (
          <>
            <p className="mt-2 text-sm text-muted">Dynasty: adjusted for age, then stretched to 12–100 again.</p>
            <Formula>
              {f(scale.scaled, 1)} × age factor {f(scale.age_mult, 2)} + youth bonus {f(scale.youth_bonus, 1)} = {f(scale.dynasty_score, 1)} → rescaled to <b>{f(scale.final, 1)}</b>
            </Formula>
          </>
        )}
        {b.sentiment.points === 0 && (
          <p className="mt-3 text-sm">
            Value <b className="font-display text-xl">{b.result.value.toFixed(1)}</b> · rank #{b.result.rank} · tier {b.result.tier}
          </p>
        )}
      </Step>

      {b.sentiment.points !== 0 && (
        <Step n={++n} title="Sentiment">
          <Sentiment b={b} scaled={scale.final} />
        </Step>
      )}
    </ol>
  )
}

const shortDay = (d: string) => new Date(`${d.length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6)}` : d}T12:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })

function Sentiment({ b, scaled }: { b: VB; scaled: number }) {
  const s = b.sentiment
  const up = s.points > 0
  return (
    <div className="space-y-2 text-sm text-muted">
      <p>
        Recent fantasy coverage, weighted by conviction, how far ahead it looks and how recent it is, adds up to a sentiment of <b className={up ? 'text-up' : 'text-down'}>{sgn(s.score)}</b> (−1 to +1). That moves the value by at most ±{f(s.max_points, 0)} points, about one tier.
      </p>
      {s.summary && (
        <p className="rounded-lg bg-white/[0.03] px-3 py-2 text-sm">
          <b className={s.summary.lean === 'positive' ? 'text-up' : s.summary.lean === 'negative' ? 'text-down' : 'text-gold'}>
            {s.summary.lean === 'positive' ? 'Positive' : s.summary.lean === 'negative' ? 'Negative' : 'Mixed'}
          </b>{' '}
          <span className="text-faint">
            ({[s.summary.conviction, s.summary.horizon?.replace(/_/g, ' ')].filter(Boolean).join(', ')})
          </span>
          : <span className="text-ink">{s.summary.text}</span>
          <span className="mt-1 block text-[11px] text-faint">
            From {s.summary.takes} recent take{s.summary.takes === 1 ? '' : 's'}, {shortDay(s.summary.from)} – {shortDay(s.summary.to)}.
          </span>
        </p>
      )}
      <Formula>
        {f(scaled, 1)} {up ? '+' : '−'} {f(Math.abs(s.points), 1)} = <b>{b.result.value.toFixed(1)}</b>
      </Formula>
      <p className="text-sm text-ink">
        Value <b className="font-display text-xl">{b.result.value.toFixed(1)}</b> · rank #{b.result.rank} · tier {b.result.tier}
      </p>
    </div>
  )
}

/** The role signals: minutes ramp after an absence, starting-role change, usage trend. */
function RoleSignals({ b }: { b: VB }) {
  const r = b.role
  if (!r) return null
  const ramp = r.minutes?.ramp
  const role = r.minutes?.role
  const starts = r.minutes?.starts
  const u = r.usage
  const items: React.ReactNode[] = []
  if (ramp) items.push(<>Back from a {ramp.missed}-game absence ({ramp.games_back} games ago) with minutes climbing (last 3: {f(ramp.last3)}). Minutes are projected at <b className="text-ink">{f(ramp.projected)}</b> instead of the blend's {f(ramp.blend)}, toward the pre-absence {f(ramp.before)}.</>)
  if (role) items.push(<>{role.change === 'promoted' ? 'New starter' : 'Moved to the bench'}: {role.starts_last5} starts in the last 5 (vs {pct(role.start_share_before)} before). Minutes moved from {f(role.from)} to <b className="text-ink">{f(role.projected)}</b>, toward the last-5 average of {f(role.last5)}.</>)
  if (u?.season != null) items.push(<>Usage rate {f(u.season)}% this season{u.recent != null ? `, ${f(u.recent)}% over the last 5` : ''}{u.multiplier && u.multiplier !== 1 ? <>: scoring and shot rates × <b className="text-ink">{f(u.multiplier, 3)}</b></> : ''}.</>)
  if (starts && starts.games) items.push(<>Started {starts.season} of {starts.games} games ({starts.last5} of the last 5).</>)
  if (!items.length) return null
  return (
    <div className="mt-2 rounded-lg bg-white/[0.03] px-3 py-2 text-sm text-muted">
      <div className="mb-1 text-[11px] font-bold uppercase tracking-widest text-faint">Role signals</div>
      <ul className="list-disc space-y-0.5 pl-4">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </div>
  )
}

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <li className="flex gap-3">
      <span className="grid size-6 shrink-0 place-items-center rounded-full bg-accent-soft text-xs font-bold text-accent">{n}</span>
      <div className="min-w-0 flex-1">
        <h3 className="mb-1.5 text-sm font-bold">{title}</h3>
        {children}
      </div>
    </li>
  )
}

function Formula({ children }: { children: React.ReactNode }) {
  return <p className="num mt-2 overflow-x-auto rounded-lg bg-white/[0.04] px-3 py-2 text-sm whitespace-nowrap">{children}</p>
}

function StatsTable({ b, points }: { b: VB; points: boolean }) {
  const rows: [string, (StatLine | VB['inputs']['projected']) | null, boolean][] = [
    ['This season', b.inputs.season, false],
    [`Last ${b.inputs.blend.recent_games} games`, b.inputs.recent, false],
    ['Last season', b.inputs.prior, false],
    ['Projected (what the value uses)', b.inputs.projected, true],
  ]
  type Line = StatLine | VB['inputs']['projected']
  const fp: [string, (l: Line) => string][] = points ? [['FP/G', (l) => f(l.fpts)]] : []
  const cols: [string, (l: Line) => string][] = [
    ['GP', (l) => ('gp' in l ? String(l.gp) : '')], ['MIN', (l) => f(l.min)],
    ...fp,
    ['PTS', (l) => f(l.pts)], ['REB', (l) => f(l.reb)], ['AST', (l) => f(l.ast)], ['STL', (l) => f(l.stl)], ['BLK', (l) => f(l.blk)],
    ['3PM', (l) => f(l.tpm)], ['TO', (l) => f(l.tov)], ['FG%', (l) => pct(l.fgp, 1)], ['FT%', (l) => pct(l.ftp, 1)],
  ]
  return (
    <div className="scrollbar-none overflow-x-auto">
      <table className="num w-full min-w-[560px] text-xs">
        <thead>
          <tr className="text-muted">
            <th className="py-1 pr-2 text-left font-semibold" />
            {cols.map(([h]) => <th key={h} className={`px-1.5 py-1 text-right font-semibold ${h === 'FP/G' ? 'text-accent' : ''}`}>{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, line, proj]) => (
            <tr key={label} className={`border-t border-line/50 ${proj ? 'font-semibold text-ink' : 'text-muted'}`}>
              <td className="py-1.5 pr-2 whitespace-nowrap">{label}</td>
              {cols.map(([h, get]) => <td key={h} className={`px-1.5 py-1.5 text-right ${h === 'FP/G' ? 'text-accent' : ''}`}>{line ? get(line) : '—'}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function PointsParts({ b }: { b: VB }) {
  const parts = b.score.parts as { stat: string; per_game: number; points_each: number; points: number }[]
  return (
    <div className="num flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm">
      {parts.map((p, i) => (
        <span key={p.stat} className="whitespace-nowrap">
          {i > 0 && <span className="text-faint"> + </span>}
          <span className={`rounded px-1.5 py-0.5 ${p.points < 0 ? 'bg-down/10' : 'bg-white/[0.04]'}`}>
            {f(p.per_game, 1)} {PTS_LABEL[p.stat as PtsStat] ?? p.stat} × {p.points_each < 0 ? `−${Math.abs(p.points_each)}` : p.points_each}
            <span className={p.points < 0 ? 'text-down' : 'text-muted'}> = {p.points < 0 ? '−' : ''}{f(Math.abs(p.points), 1)}</span>
          </span>
        </span>
      ))}
      <span className="whitespace-nowrap"> = <b className="text-accent">{f(b.score.per_game_score, 1)} FP/G</b></span>
    </div>
  )
}

function CatParts({ b }: { b: VB }) {
  const parts = b.score.parts as { cat: string; z: number }[]
  return (
    <>
      <p className="mb-2 text-xs text-muted">
        Each category: how many standard deviations above (+) or below (−) the average of the top {b.score.pool_size} players.
        FG% and FT% are weighted by attempts; fewer turnovers count as positive. The score is the sum.
      </p>
      <div className="num flex flex-wrap gap-1.5 text-sm">
        {parts.map((p) => (
          <span key={p.cat} className={`rounded px-1.5 py-0.5 ${p.z >= 0 ? 'bg-up/10 text-up' : 'bg-down/10 text-down'}`}>
            {CAT_LABEL[p.cat as Cat] ?? p.cat} {sgn(p.z)}
          </span>
        ))}
        <span className="px-1 py-0.5"> = <b className="text-accent">{sgn(b.score.per_game_score)}</b></span>
      </div>
    </>
  )
}

function Availability({ b, total }: { b: VB; total: boolean }) {
  const a = b.availability
  const out = a.injury_status === 'out'
  const ret = a.expected_return ? new Date(`${a.expected_return}T12:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : null
  return (
    <div className="space-y-1 text-sm text-muted">
      <p>
        Played <b className="text-ink">{pct(a.rate)}</b> of team games (this season and last, capped between 60% and 95%).
        {out && (ret
          ? <> Out until about <b className="text-down">{ret}</b> (projected return): <b className="text-ink">{a.games_out}</b> games, {pct(a.missed_share)} of what's left.</>
          : <> Out with no return date: assumed to miss the next few games.</>)}
        {!out && a.injury_status !== 'healthy' && <> Listed {a.injury_status.replace('_', '-')} for the next game.</>}
      </p>
      {total ? (
        <p>
          {b.total.games_weight >= 1
            ? <>Expected games = team games left {out ? 'after the return ' : ''}× share of games played = <b className="text-ink">{f(b.total.expected_games)}</b>.</>
            : b.total.games_weight <= 0
              ? <>{b.settings.source_label} credits every remaining game not ruled out by injury: <b className="text-ink">{f(b.total.expected_games)}</b> games (missed-games history alone would say {f(b.total.projected_games)}).</>
              : <>{b.settings.source_label} counts {pct(b.total.games_weight)} of the missed-games history: <b className="text-ink">{f(b.total.expected_games)}</b> games credited (full track record: {f(b.total.projected_games)}; Durability uses that).</>}
        </p>
      ) : (
        <p>
          {b.settings.source_label === 'Per-Game'
            ? 'Per-Game values ignore missed games and injuries: the multiplier is 1.'
            : <>Multiplier = {a.source.base} + {a.source.slope} × min({pct(a.rate)} ÷ {pct(a.source.full_credit_rate)}, 1){out ? ', then reduced for the injury' : ''} = <b className="text-ink">{f(a.multiplier, 3)}</b>.</>}
        </p>
      )}
    </div>
  )
}
