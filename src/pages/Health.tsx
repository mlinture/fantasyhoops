import { useEffect, useState } from 'react'
import { actOnNewsAdjustment, actOnStatusFlag, adminLogin, adminLogout, fetchHealth, fetchNewsAdjustments, fetchStatusFlags, formatAsOf, runNewsAgent, type Health as HealthData, type NewsAgentState, type StatusFlag } from '../lib/api'
import { useAdmin } from '../lib/admin'
import { Link } from 'react-router-dom'
import { Card, SectionTitle } from '../components/ui'

const TONE: Record<string, string> = { ok: 'bg-up/15 text-up', alert: 'bg-gold/15 text-gold', error: 'bg-down/15 text-down', running: 'bg-accent-soft text-accent' }

/** Admin (D64): sign in with the admin key, then data health and player status. Not linked from the public site. */
export default function Admin() {
  const { admin, refresh } = useAdmin()
  const [key, setKey] = useState('')
  const [err, setErr] = useState<string | null>(null)
  if (!admin) {
    return (
      <div className="mx-auto max-w-sm py-16">
        <SectionTitle sub="Enter the admin key (backend/data/admin_token, or FH_ADMIN_TOKEN).">Admin</SectionTitle>
        <form className="mt-4 space-y-3" onSubmit={async (e) => {
          e.preventDefault()
          setErr(null)
          try { await adminLogin(key); setKey(''); refresh() } catch { setErr('Wrong admin key.') }
        }}>
          <input type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder="Admin key" autoComplete="current-password"
            className="w-full rounded-xl border border-line bg-panel px-3 py-2 text-sm focus:border-accent focus:outline-none" />
          {err && <p className="text-sm text-down">{err}</p>}
          <button className="w-full rounded-xl bg-accent py-2 text-sm font-semibold text-black">Sign in</button>
        </form>
      </div>
    )
  }
  return (
    <div className="space-y-4">
      <div className="flex justify-end">
        <button onClick={async () => { await adminLogout(); refresh() }} className="rounded-lg bg-white/5 px-3 py-1 text-xs font-semibold hover:bg-white/10">Sign out</button>
      </div>
      <Health />
    </div>
  )
}

/** Ingestion health (brief §9 admin): every job's last run, recent alerts, event backlog, ID mapping. */
function Health() {
  const [h, setH] = useState<HealthData | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const ctl = new AbortController()
    const load = () => fetchHealth(ctl.signal).then(setH).catch((e: Error) => e.name !== 'AbortError' && setError(e.message))
    load()
    const t = setInterval(load, 30_000)
    return () => {
      clearInterval(t)
      ctl.abort()
    }
  }, [])
  if (error) return <p className="py-20 text-center text-down">{error}</p>
  if (!h) return <p className="py-20 text-center text-muted">Loading…</p>
  const jobs = Object.entries(h.jobs).sort((a, b) => a[0].localeCompare(b[0]))
  const cov = h.id_mapping
  const open = h.recent_alerts.filter((a) => !a.resolved)
  return (
    <div className="space-y-4">
      <SectionTitle sub={`Projections built from data as of ${h.data_as_of ? formatAsOf(h.data_as_of) : '—'}. Refreshes every 30 seconds.`}>Data health</SectionTitle>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Tile label="Open alerts" value={String(open.length)} sub={h.recent_alerts.length > open.length ? `${h.recent_alerts.length - open.length} resolved since` : undefined} tone={open.length ? 'warn' : 'ok'} />
        <Tile label="Events waiting" value={String(h.events_pending)} tone={h.events_pending > 20 ? 'warn' : 'ok'} />
        <Tile label="Player ID mapping" value={cov.coverage == null ? '—' : `${(cov.coverage * 100).toFixed(1)}%`} sub={`${cov.open_reviews} to review${cov.unmatched_history ? ` · ${cov.unmatched_history} old-season names with no current player` : ''}`} tone={(cov.coverage ?? 1) >= 0.98 ? 'ok' : 'warn'} />
        <Tile label="Source mismatches" value={String(h.reconciliation_diffs)} sub="logged by reconciliation" tone={h.reconciliation_diffs ? 'warn' : 'ok'} />
      </div>
      <NewsAgent />
      <StatusFlags />
      <Card className="overflow-hidden">
        <h2 className="p-4 pb-2 font-display text-xl font-bold uppercase">Jobs</h2>
        <div className="scrollbar-none overflow-x-auto">
          <table className="num w-full min-w-[640px] text-sm">
            <thead><tr className="text-xs text-muted">
              <th className="px-4 py-2 text-left font-semibold">Job</th><th className="px-2 py-2 text-left font-semibold">Status</th>
              <th className="px-2 py-2 text-right font-semibold">Rows</th><th className="px-2 py-2 text-left font-semibold">Source</th>
              <th className="px-2 py-2 text-left font-semibold">Finished</th><th className="px-4 py-2 text-left font-semibold">Message</th>
            </tr></thead>
            <tbody>
              {jobs.map(([name, j]) => (
                <tr key={name} className="border-t border-line/60">
                  <td className="px-4 py-2 font-semibold">{name}</td>
                  <td className="px-2 py-2"><span className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${TONE[j.status] ?? ''}`}>{j.status}</span></td>
                  <td className="px-2 py-2 text-right">{j.rows}</td>
                  <td className="px-2 py-2 text-muted">{j.source ?? '—'}</td>
                  <td className="px-2 py-2 text-muted">{j.finished_at ? formatAsOf(j.finished_at) : '—'}</td>
                  <td className="max-w-xs truncate px-4 py-2 text-xs text-muted" title={j.message ?? ''}>{j.message ?? ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      {h.recent_alerts.length > 0 && (
        <Card className="p-4">
          <h2 className="mb-2 font-display text-xl font-bold uppercase">Recent alerts</h2>
          <ul className="space-y-1.5 text-sm">
            {h.recent_alerts.map((a, i) => (
              <li key={i} className={`flex flex-wrap gap-x-2 ${a.resolved ? 'opacity-50' : ''}`}>
                <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold uppercase ${a.resolved ? 'bg-white/5 text-muted' : TONE[a.status] ?? ''}`}>{a.resolved ? 'resolved' : a.status}</span>
                <span className="font-semibold">{a.job}</span>
                <span className="text-muted">{formatAsOf(a.at)}</span>
                <span className="w-full text-xs text-muted">{a.message}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  )
}

function Tile({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone: 'ok' | 'warn' }) {
  return (
    <Card className="p-4">
      <div className="text-xs font-bold uppercase tracking-widest text-muted">{label}</div>
      <div className={`num mt-1 font-display text-3xl font-bold ${tone === 'warn' ? 'text-gold' : ''}`}>{value}</div>
      {sub && <div className="text-xs text-faint">{sub}</div>}
    </Card>
  )
}

const KIND: Record<StatusFlag['kind'], { label: string; confirm: string | null }> = {
  career: { label: 'Retired / stepped away', confirm: 'Confirm: no value now or in dynasty' },
  season: { label: 'Out for the season', confirm: 'Confirm: no redraft value' },
  suspended: { label: 'Suspended', confirm: 'Confirm: mark out' },
  waived: { label: 'Waived / released', confirm: null },
  traded: { label: 'Traded', confirm: null },
}

/** Possible status changes found in ESPN news and Locked On takes (D62). Confirming applies the override. */
const NEWS_KIND: Record<string, string> = {
  injury: 'Injury', return: 'Return', minutes_limit: 'Minutes limit', trade: 'Trade', signing: 'Signing', waived: 'Waived',
  suspension: 'Suspension', season_over: 'Season over', retired: 'Retired', role: 'Role',
}

function adjustmentLine(a: NewsAgentState['adjustments'][number]): string {
  const parts: string[] = []
  if (a.status) parts.push(a.status.replace('_', '-'))
  if (a.expected_return) parts.push(`back ${a.expected_return}`)
  if (a.minutes_cap) parts.push(`${a.minutes_cap} min cap`)
  if (a.new_team) parts.push(`to ${a.new_team}`)
  return parts.join(' · ')
}

function NewsAgent() {
  const [data, setData] = useState<NewsAgentState | null>(null)
  const [busy, setBusy] = useState<number | 'run' | null>(null)
  const load = () => fetchNewsAdjustments('open').then(setData).catch(() => setData({ adjustments: [], items_read: 0, last_run: null }))
  useEffect(() => { load() }, [])
  const act = async (id: number, action: 'confirm' | 'revert') => {
    setBusy(id)
    try { await actOnNewsAdjustment(id, action) } finally { setBusy(null); load() }
  }
  const run = async () => {
    setBusy('run')
    try { await runNewsAgent() } finally { setBusy(null); load() }
  }
  const rows = data?.adjustments ?? []
  return (
    <Card className="p-4">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">News agent</h2>
        <div className="flex items-center gap-3">
          <span className="text-xs text-faint">
            {data?.last_run ? `Last run ${formatAsOf(data.last_run.at)} · ${data.last_run.status}` : 'Not run yet'} · runs every 20 minutes
          </span>
          <button disabled={busy === 'run'} onClick={run}
            className="rounded-lg bg-white/5 px-2.5 py-1 text-xs font-semibold hover:bg-white/10 disabled:opacity-50">
            {busy === 'run' ? 'Running…' : 'Run now'}
          </button>
        </div>
      </div>
      {!data ? <p className="text-sm text-muted">Loading…</p> : rows.length === 0 ? (
        <p className="text-sm text-muted">No changes in effect.</p>
      ) : (
        <ul className="divide-y divide-line/60">
          {rows.map((a) => (
            <li key={a.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <Link to={`/player/${a.player_id}`} className="font-semibold hover:text-accent">{a.name}</Link>
                  <span className="rounded bg-accent/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-accent">{NEWS_KIND[a.kind] ?? a.kind}</span>
                  {a.state === 'pending' && <span className="rounded bg-gold/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-gold">Needs a look</span>}
                  {a.state === 'noted' && <span className="text-[10px] font-bold uppercase text-faint">Noted only</span>}
                  <span className="text-xs text-faint">{adjustmentLine(a)}{a.published_at ? ` · ${formatAsOf(a.published_at)}` : ''}</span>
                </div>
                <p className="mt-0.5 text-xs text-muted">{a.summary}</p>
                {safeUrl(a.url) && <a href={safeUrl(a.url)} target="_blank" rel="noopener noreferrer" className="text-xs text-accent hover:underline">Read more</a>}
              </div>
              <div className="flex shrink-0 gap-2">
                {a.state === 'pending' && (
                  <button disabled={busy === a.id} onClick={() => act(a.id, 'confirm')}
                    className="rounded-lg bg-accent px-2.5 py-1 text-xs font-semibold text-black disabled:opacity-50">Apply</button>
                )}
                <button disabled={busy === a.id} onClick={() => act(a.id, 'revert')}
                  className="rounded-lg bg-white/5 px-2.5 py-1 text-xs font-semibold hover:bg-white/10 disabled:opacity-50">
                  {a.state === 'pending' ? 'Dismiss' : 'Revert'}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

function StatusFlags() {
  const [flags, setFlags] = useState<StatusFlag[] | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const load = () => fetchStatusFlags('pending').then(setFlags).catch(() => setFlags([]))
  useEffect(() => { load() }, [])
  const act = async (id: number, action: 'confirm' | 'dismiss') => {
    setBusy(id)
    try { await actOnStatusFlag(id, action) } finally { setBusy(null); load() }
  }
  return (
    <Card className="p-4">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase">Player status</h2>
        <span className="text-xs text-faint">From the news and expert takes, checked every 30 minutes</span>
      </div>
      {!flags ? <p className="text-sm text-muted">Loading…</p> : flags.length === 0 ? (
        <p className="text-sm text-muted">Nothing to confirm.</p>
      ) : (
        <ul className="divide-y divide-line/60">
          {flags.map((f) => (
            <li key={f.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <Link to={`/player/${f.player_id}`} className="font-semibold hover:text-accent">{f.name}</Link>
                  <span className="rounded bg-gold/15 px-1.5 py-0.5 text-[10px] font-bold uppercase text-gold">{KIND[f.kind].label}</span>
                  <span className="text-xs text-faint">{f.source === 'espn_news' ? 'News' : 'Expert takes'}{f.published_at ? ` · ${formatAsOf(f.published_at)}` : ''}</span>
                </div>
                <p className="mt-0.5 text-xs text-muted">{f.detail || f.headline}</p>
                {safeUrl(f.url) && <a href={safeUrl(f.url)} target="_blank" rel="noopener noreferrer" className="text-xs text-accent hover:underline">Read more</a>}
              </div>
              <div className="flex shrink-0 gap-2">
                {KIND[f.kind].confirm && (
                  <button disabled={busy === f.id} onClick={() => act(f.id, 'confirm')}
                    className="rounded-lg bg-accent px-2.5 py-1 text-xs font-semibold text-black disabled:opacity-50">{KIND[f.kind].confirm}</button>
                )}
                <button disabled={busy === f.id} onClick={() => act(f.id, 'dismiss')}
                  className="rounded-lg bg-white/5 px-2.5 py-1 text-xs font-semibold hover:bg-white/10 disabled:opacity-50">{KIND[f.kind].confirm ? 'Dismiss' : 'Noted'}</button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

/** Links come from news feeds: only plain web links, never javascript: or data: URLs. */
function safeUrl(u: string | null | undefined): string | undefined {
  if (!u) return undefined
  try {
    const p = new URL(u)
    return p.protocol === 'https:' || p.protocol === 'http:' ? p.href : undefined
  } catch {
    return undefined
  }
}
