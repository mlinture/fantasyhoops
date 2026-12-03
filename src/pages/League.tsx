import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useData, useSettings } from '../lib/settings'
import {
  ALL_CATS, CAT_LABEL, CAT_PRESETS, DEFAULT_LEAGUE, PENDING_CATS, POINT_PRESETS, PTS_LABEL, PTS_STATS,
  leagueLabel, orderCats, type Cat, type PtsStat,
} from '../lib/league'
import { parseEspnLeagueId, parseFantraxLeagueId, parseSleeperInput } from '../lib/sync'
import {
  activateConfig, deleteConfig, deleteLeague, errorMessage, fetchSavedConfigs, importEspnLeague, importSleeperLeague, saveConfig, sleeperLookup,
  type ImportResult, type SavedConfig, type SleeperLeagueChoice,
} from '../lib/api'
import { Card, Segmented, SectionTitle } from '../components/ui'

export default function League() {
  const { league: current, manualLeague: league, setLeague, scoringLeagueId } = useSettings()
  const platform = current.source === 'sleeper' ? 'Sleeper' : 'ESPN'

  // Your own scoring, used until a league is imported (ESPN points by default); imported leagues keep their own.
  const edit = (patch: Partial<typeof league>) => setLeague({ ...league, ...patch, source: 'manual', name: undefined })

  return (
    <div className="space-y-4">
      <SectionTitle>Leagues</SectionTitle>

      <Card className="flex items-center justify-between gap-3 p-4">
        <div>
          <div className="text-xs font-bold uppercase tracking-widest text-muted">Scoring now</div>
          <div className="mt-0.5 font-display text-2xl font-bold">{scoringLeagueId != null ? current.name ?? leagueLabel(current) : leagueLabel(current)}</div>
          <div className="text-xs text-faint">{scoringLeagueId != null
            ? `${current.scoring === 'points' ? 'Points' : `${current.cats.length} categories`} · from ${platform}`
            : 'Set below'}</div>
        </div>
        <Link to="/" className="shrink-0 rounded-xl bg-accent px-4 py-2 text-sm font-bold text-black">See rankings</Link>
      </Card>

      <SyncedRules />
      <ConnectCard initial={current.source === 'sleeper' ? 'sleeper' : 'espn'} />

      <div className="flex items-center gap-3 pt-2">
        <span className="h-px flex-1 bg-line" />
        <span className="text-xs font-bold uppercase tracking-widest text-faint">or set scoring by hand</span>
        <span className="h-px flex-1 bg-line" />
      </div>

      <Card className="space-y-5 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="font-display text-xl font-bold uppercase">Scoring type</h2>
          <Segmented
            value={league.scoring}
            onChange={(scoring) => edit({ scoring })}
            options={[{ value: 'cats', label: 'Categories' }, { value: 'points', label: 'Points' }]}
          />
        </div>

        {league.scoring === 'cats' ? (
          <CatsEditor cats={league.cats} onChange={(cats) => edit({ cats })} />
        ) : (
          <PointsEditor weights={league.weights} onChange={(weights) => edit({ weights })} />
        )}

        <button onClick={() => setLeague(DEFAULT_LEAGUE)} className="text-sm font-semibold text-muted hover:text-ink">
          Reset to defaults
        </button>
      </Card>

      <SavedConfigs />
    </div>
  )
}

const SEEDING: Record<string, string> = { TOTAL_POINTS_SCORED: 'points for', H2H_RECORD: 'head-to-head record', INTRA_DIVISION_RECORD: 'division record' }
const LOCK: Record<string, string> = { INDIVIDUAL_GAME: 'each player locks at tip-off', DAILY: 'lineups lock daily', WEEKLY: 'lineups lock weekly' }

/** Everything we read from the synced league, so you can check it matches your league. */
function SyncedRules() {
  const { leagueDetail: d } = useData()
  const src = d?.source
  if (!d || !src) return null
  const st = d.settings
  const acq = src.acquisition
  const r = src.rules
  const weights = Object.entries(st.points_weights).filter(([, v]) => v)
  const slots = Object.entries(st.roster_slots).filter(([, n]) => n > 0)
  const deadline = src.trade?.deadline ? new Date(src.trade.deadline).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : null
  const waivers = acq?.type
    ? [acq.type === 'WAIVERS_TRADITIONAL' ? 'Rolling waiver order' : acq.type.replace(/_/g, ' ').toLowerCase(),
       acq.waiver_hours ? `${acq.waiver_hours}h on waivers` : null,
       acq.budget ? `FAAB budget ${acq.budget}` : null].filter(Boolean).join(', ')
    : '—'
  const sleeper = src.platform === 'sleeper'
  const platform = sleeper ? 'Sleeper' : 'ESPN'
  const rows: [string, React.ReactNode][] = [
    ['Scoring', d.scoring_type === 'points'
      ? <span className="flex flex-wrap gap-1.5">{weights.map(([k, v]) => <span key={k} className="rounded bg-white/5 px-1.5">{PTS_LABEL[k as PtsStat] ?? k} {v > 0 ? '+' : ''}{v}</span>)}</span>
      : `${d.scoring_type === 'roto' ? 'Rotisserie' : d.matchup_format === 'each_category' ? 'H2H each category' : 'H2H most categories'}: ${st.categories.map((c) => CAT_LABEL[c as Cat] ?? c).join(', ')}`],
    ['Roster', slots.map(([k, n]) => `${n > 1 ? `${n}× ` : ''}${k === 'BENCH' ? 'Bench' : k}`).join(' · ')],
    ['Pickups', acq ? (acq.limit == null ? 'No weekly limit' : (acq.scales_with_days || acq.per === 'day' ? `${Math.round(acq.limit * 7)} per matchup` : `${acq.limit} per matchup`)) + (acq.season_limit != null ? `, ${acq.season_limit} per season` : '') : '—'],
    ['Waivers', waivers],
    ['Trades', `${deadline ? `deadline ${deadline}` : 'no deadline'}${src.trade?.veto_votes ? `, ${src.trade.veto_votes} veto votes overturn a trade` : ''}`],
    ['Season', `${st.regular_season_weeks} weeks · top ${st.playoff_teams} make the playoffs${r?.playoff_seeding_rule ? ` · tiebreak: ${SEEDING[r.playoff_seeding_rule] ?? r.playoff_seeding_rule.toLowerCase()}` : ''}`],
    ['Lineups', sleeper
      ? (r?.lock_in ? 'Lock-in: one game per player counts' : 'Every game a starter plays counts')
      : r?.lineup_lock ? LOCK[r.lineup_lock] ?? r.lineup_lock.toLowerCase() : '—'],
  ]
  if (r?.divisions && r.divisions.length > 1) rows.push(['Divisions', r.divisions.join(', ')])
  if (r?.games_limits && Object.keys(r.games_limits).length) rows.push(['Games limits', 'set (not modelled yet)'])
  return (
    <Card className="p-5">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-display text-xl font-bold uppercase"><span className="mr-2 rounded px-1.5 py-0.5 align-middle text-[10px] text-white" style={{ background: sleeper ? '#14b8a6' : '#d00' }}>{platform}</span>{d.name} rules</h2>
        <span className="text-xs text-faint">read from {platform} · synced {new Date(src.synced_at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</span>
      </div>
      <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[8rem_1fr]">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-xs font-bold uppercase tracking-widest text-muted sm:pt-0.5">{k}</dt>
            <dd className="text-ink/90">{v}</dd>
          </div>
        ))}
      </dl>
      {src.unsupported.length > 0 && <p className="mt-3 text-xs text-gold">Not scored yet: {src.unsupported.join(', ')}.</p>}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-faint">Change these on {platform}. They sync nightly.</p>
        <RemoveLeague id={d.league_id} name={d.name} />
      </div>
    </Card>
  )
}

/** Deletes the league from this site (rosters, results and any saved ESPN cookies). Two clicks. */
function RemoveLeague({ id, name }: { id: number; name: string }) {
  const { reloadLeague } = useSettings()
  const [armed, setArmed] = useState(false)
  const [state, setState] = useState<{ busy: boolean; error: string | null }>({ busy: false, error: null })
  useEffect(() => { setArmed(false) }, [id])
  const remove = async () => {
    setState({ busy: true, error: null })
    try {
      await deleteLeague(id)
      setArmed(false)
      setState({ busy: false, error: null })
      reloadLeague()
    } catch (e) {
      setState({ busy: false, error: errorMessage(e) })
    }
  }
  if (!armed) return <button onClick={() => setArmed(true)} className="text-xs font-semibold text-muted hover:text-down">Remove league</button>
  return (
    <span className="flex items-center gap-2 text-xs">
      <span className="text-muted">Remove {name} from this site?</span>
      <button onClick={remove} disabled={state.busy} className="rounded-lg bg-down px-2.5 py-1 font-bold text-white">{state.busy ? 'Removing…' : 'Remove'}</button>
      <button onClick={() => setArmed(false)} className="font-semibold text-muted hover:text-ink">Cancel</button>
      {state.error && <span className="text-down">{state.error}</span>}
    </span>
  )
}

type Platform = 'espn' | 'yahoo' | 'sleeper' | 'fantrax'

// ESPN first: it's the primary platform. Each tab re-themes the panel in that platform's color.
const PLATFORMS: { id: Platform; label: string; color: string; status: 'live' | 'soon' }[] = [
  { id: 'espn', label: 'ESPN', color: '#d00', status: 'live' },
  { id: 'yahoo', label: 'Yahoo', color: '#6001d2', status: 'soon' },
  { id: 'sleeper', label: 'Sleeper', color: '#14b8a6', status: 'live' },
  { id: 'fantrax', label: 'Fantrax', color: '#2563eb', status: 'soon' },
]

function ConnectCard({ initial }: { initial: Platform }) {
  const [tab, setTab] = useState<Platform>(initial)
  const active = PLATFORMS.find((x) => x.id === tab)!

  return (
    <Card className="overflow-hidden">
      <div className="p-5 pb-3">
        <h2 className="font-display text-xl font-bold uppercase">Connect your league</h2>
        <p className="mt-1 text-sm text-muted">Imports scoring, rosters, schedule and standings.</p>
      </div>

      <div role="tablist" aria-label="Platform" className="grid grid-cols-4 gap-1 px-3 sm:flex sm:gap-1.5 sm:px-5">
        {PLATFORMS.map((x) => {
          const on = x.id === tab
          return (
            <button
              key={x.id} role="tab" id={`tab-${x.id}`} aria-selected={on} aria-controls="platform-panel" onClick={() => setTab(x.id)}
              className={`flex shrink-0 flex-col items-center justify-center gap-0.5 rounded-t-xl border border-b-0 px-1 py-2 font-display text-sm font-bold uppercase tracking-wide transition sm:flex-row sm:gap-1.5 sm:px-4 sm:text-base ${on ? 'text-white' : 'border-transparent text-muted hover:text-ink'}`}
              style={on ? { background: x.color, borderColor: x.color } : undefined}
            >
              {x.label}
              {x.status === 'soon' && <span className="rounded bg-black/25 px-1 font-sans text-[9px] tracking-normal normal-case">soon</span>}
            </button>
          )
        })}
      </div>

      <div
        role="tabpanel" id="platform-panel" aria-labelledby={`tab-${tab}`} className="border-t-2 p-5"
        style={{ borderColor: active.color, background: `linear-gradient(180deg, ${active.color}2e, transparent 75%)` }}
      >
        {tab === 'espn' && <EspnPanel />}
        {tab === 'yahoo' && <YahooPanel color={active.color} />}
        {tab === 'sleeper' && <SleeperPanel color={active.color} />}
        {tab === 'fantrax' && <FantraxPanel color={active.color} />}
      </div>
    </Card>
  )
}

function IdInput({ id, label, value, onChange, placeholder, check, type = 'text' }: {
  id: string; label: React.ReactNode; value: string; onChange: (v: string) => void; placeholder: string
  check: { ok: boolean; text: string } | null; type?: string
}) {
  return (
    <div className="space-y-1.5">
      <label className="block text-sm font-semibold" htmlFor={id}>{label}</label>
      <input
        id={id} type={type} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder}
        autoComplete="off" spellCheck={false}
        className="w-full rounded-xl border border-line bg-panel px-3.5 py-2.5 text-sm placeholder:text-faint focus:border-accent focus:outline-none"
      />
      {check && <p className={`text-xs ${check.ok ? 'text-up' : 'text-down'}`}>{check.text}</p>}
    </div>
  )
}

/** Numbered how-to steps. */
function Steps({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="group rounded-xl border border-line/70 bg-bg/40 open:bg-bg/60" open>
      <summary className="cursor-pointer list-none px-4 py-2.5 text-sm font-bold">
        <span className="mr-1.5 inline-block text-faint transition group-open:rotate-90">›</span>{title}
      </summary>
      <ol className="list-decimal space-y-1.5 px-4 pb-3.5 pl-9 text-sm text-ink/85 marker:font-bold marker:text-faint">{children}</ol>
    </details>
  )
}
const K = ({ children }: { children: React.ReactNode }) => <kbd className="rounded border border-line bg-white/5 px-1 font-mono text-[11px]">{children}</kbd>
const Code = ({ children }: { children: React.ReactNode }) => <code className="rounded bg-white/5 px-1 font-mono text-[12px]">{children}</code>

function EspnPanel() {
  const { adoptLeague } = useSettings()
  const [v, setV] = useState('')
  const [isPrivate, setPrivate] = useState(false)
  const [s2, setS2] = useState('')
  const [swid, setSwid] = useState('')
  const [state, setState] = useState<{ busy: boolean; error: string | null; result: ImportResult | null }>({ busy: false, error: null, result: null })
  const leagueId = parseEspnLeagueId(v)
  const swidOk = /^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$/i.test(swid.trim())
  const canSync = !!leagueId && (!isPrivate || (s2.trim().length > 20 && swidOk)) && !state.busy

  const sync = async () => {
    setState({ busy: true, error: null, result: null })
    try {
      const r = await importEspnLeague(leagueId!, isPrivate ? s2.trim() : undefined, isPrivate ? swid.trim() : undefined)
      // Selecting it is enough: a synced league is always scored by its own settings (your League-page ones are kept).
      adoptLeague(r.league_id, r.my_team_id)
      setS2('')
      setSwid('')
      setState({ busy: false, error: null, result: r })
    } catch (e) {
      setState({ busy: false, error: errorMessage(e), result: null })
    }
  }

  return (
    <div className="space-y-4">
      <Steps title="Connect ESPN">
        <li>Copy your league's address from <b>fantasy.espn.com</b> (it contains <Code>leagueId=12345678</Code>), or just the number.</li>
        <li><b>Private league?</b> You'll also need two cookies, <Code>espn_s2</Code> and <Code>SWID</Code>, from a browser signed in to ESPN:
          <ul className="mt-1 list-disc space-y-1 pl-5 text-ink/75">
            <li><b>Chrome / Edge:</b> on fantasy.espn.com press <K>F12</K> (Mac: <K>⌥</K><K>⌘</K><K>I</K>) → <i>Application</i> tab → <i>Storage → Cookies → https://fantasy.espn.com</i>. Copy the <i>Value</i> of each.</li>
            <li><b>Safari:</b> turn on <i>Settings → Advanced → Show features for web developers</i>, then <i>Develop → Show Web Inspector → Storage → Cookies</i>.</li>
            <li><b>Firefox:</b> <K>F12</K> → <i>Storage</i> → <i>Cookies</i>.</li>
          </ul>
        </li>
        <li>Syncs nightly. <i>Sync now</i> on My Team updates it anytime.</li>
      </Steps>

      <IdInput
        id="espn-league" label="ESPN league link or ID" value={v} onChange={setV}
        placeholder="https://fantasy.espn.com/basketball/league?leagueId=…"
        check={v ? (leagueId ? { ok: true, text: `League ID ${leagueId}` } : { ok: false, text: 'No league ID found in that link' }) : null}
      />
      <label className="flex items-center gap-2 text-sm font-semibold">
        <input type="checkbox" checked={isPrivate} onChange={(e) => setPrivate(e.target.checked)} className="size-4 accent-[#d00]" />
        My league is private
      </label>
      {isPrivate && (
        <div className="space-y-3 rounded-xl border border-line/70 bg-bg/40 p-3">
          <IdInput id="espn-s2" label={<>espn_s2 <span className="font-normal text-faint">(a long string, often starting AE…)</span></>} value={s2} onChange={setS2}
            placeholder="AEB…" type="password" check={s2 && s2.trim().length <= 20 ? { ok: false, text: 'That looks too short. Copy the whole value.' } : null} />
          <IdInput id="espn-swid" label={<>SWID <span className="font-normal text-faint">(looks like {'{1A2B3C4D-…}'})</span></>} value={swid} onChange={setSwid}
            placeholder="{XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX}" check={swid && !swidOk ? { ok: false, text: "That isn't a SWID. It's 36 characters in braces." } : null} />
          <p className="text-xs text-faint">These sign in to your ESPN account. They're kept on the server to re-sync your league and never shown again. Removing the league deletes them.</p>
          <p className="text-xs text-faint">Stored on the server and only sent to ESPN. If they stop working, paste new ones.</p>
        </div>
      )}
      <button disabled={!canSync} onClick={sync}
        className="w-full rounded-xl px-4 py-2.5 text-sm font-bold text-white transition disabled:cursor-not-allowed disabled:opacity-50"
        style={{ background: '#d00' }}>
        {state.busy ? 'Syncing…' : 'Sync ESPN league'}
      </button>
      {state.error && <p className="rounded-xl bg-down/10 p-3 text-sm text-down">{state.error}</p>}
      {state.result && (
        <div className="rounded-xl bg-up/10 p-3 text-sm">
          <p className="font-semibold text-up">{state.result.created ? 'Connected' : 'Re-synced'} {state.result.name}: {state.result.teams} teams.</p>
          {state.result.my_team_id == null && <p className="mt-1 text-muted">Pick your team on My Team.</p>}
          {state.result.unsupported.length > 0 && <p className="mt-1 text-gold">Not scored yet: {state.result.unsupported.join(', ')}.</p>}
          {state.result.unmapped_players > 0 && <p className="mt-1 text-muted">{state.result.unmapped_players} rostered player{state.result.unmapped_players === 1 ? '' : 's'} couldn't be matched and are left out.</p>}
          {state.result.notes.map((n) => <p key={n} className="mt-1 text-muted">{n}</p>)}
          <Link to="/team" className="mt-2 inline-block font-bold text-accent">Open My Team →</Link>
        </div>
      )}
    </div>
  )
}

function Soon({ color, children }: { color: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed p-3 text-sm text-ink/80" style={{ borderColor: `${color}88` }}>
      <b>Coming soon.</b> {children} For now, set your scoring by hand below.
    </div>
  )
}

function YahooPanel({ color }: { color: string }) {
  return (
    <div className="space-y-4">
      <Steps title="Yahoo">
        <li>You'll sign in with Yahoo and pick your leagues.</li>
        <li>Your scoring is under <i>League → Settings</i> on Yahoo.</li>
      </Steps>
      <Soon color={color}>{null}</Soon>
    </div>
  )
}

function SleeperPanel({ color }: { color: string }) {
  const { adoptLeague } = useSettings()
  const [v, setV] = useState('')
  const [choices, setChoices] = useState<{ username: string; leagues: SleeperLeagueChoice[] } | null>(null)
  const [state, setState] = useState<{ busy: boolean; error: string | null; result: ImportResult | null }>({ busy: false, error: null, result: null })
  const parsed = parseSleeperInput(v)

  const connect = async (leagueId: string, username?: string) => {
    setState({ busy: true, error: null, result: null })
    try {
      const r = await importSleeperLeague(leagueId, username)
      adoptLeague(r.league_id, r.my_team_id)
      setChoices(null)
      setState({ busy: false, error: null, result: r })
    } catch (e) {
      setState({ busy: false, error: errorMessage(e), result: null })
    }
  }
  const go = async () => {
    if (!parsed) return
    if (parsed.kind === 'league') return connect(parsed.value)
    setState({ busy: true, error: null, result: null })
    try {
      const c = await sleeperLookup(parsed.value)
      if (c.leagues.length === 1) return connect(c.leagues[0].league_id, c.username)
      setChoices(c)
      setState({ busy: false, error: c.leagues.length ? null : `@${c.username} has no NBA leagues this season.`, result: null })
    } catch (e) {
      setState({ busy: false, error: errorMessage(e), result: null })
    }
  }

  return (
    <div className="space-y-4">
      <Steps title="Connect Sleeper">
        <li>Enter your <b>username</b> or a <b>league ID</b>. No sign-in needed.</li>
        <li>Lock-in leagues are supported. My Team shows when to lock a score.</li>
      </Steps>
      <IdInput
        id="sleeper-input" label="Sleeper username or league ID" value={v} onChange={(x) => { setV(x); setChoices(null) }} placeholder="username or 1048…"
        check={v ? (parsed ? { ok: true, text: parsed.kind === 'user' ? `Your NBA leagues, @${parsed.value}` : `League ID ${parsed.value}` } : { ok: false, text: "That isn't a Sleeper username or league ID" }) : null}
      />
      <button disabled={!parsed || state.busy} onClick={go}
        className="w-full rounded-xl px-4 py-2.5 text-sm font-bold text-white transition disabled:cursor-not-allowed disabled:opacity-50"
        style={{ background: color }}>
        {state.busy ? 'Syncing…' : parsed?.kind === 'user' ? 'Find my leagues' : 'Sync Sleeper league'}
      </button>
      {choices && choices.leagues.length > 1 && (
        <div className="space-y-2">
          <div className="text-xs font-bold uppercase tracking-widest text-muted">Pick a league</div>
          {choices.leagues.map((l) => (
            <button key={l.league_id} disabled={state.busy} onClick={() => connect(l.league_id, choices.username)}
              className="flex w-full items-center justify-between rounded-xl border border-line px-3.5 py-2.5 text-left text-sm hover:border-accent disabled:opacity-50">
              <span className="font-semibold">{l.name ?? l.league_id}</span>
              <span className="text-xs text-faint">{l.teams ? `${l.teams} teams · ` : ''}{l.lock_in ? 'lock-in' : 'every game counts'}</span>
            </button>
          ))}
        </div>
      )}
      {state.error && <p className="rounded-xl bg-down/10 p-3 text-sm text-down">{state.error}</p>}
      {state.result && (
        <div className="rounded-xl bg-up/10 p-3 text-sm">
          <p className="font-semibold text-up">{state.result.created ? 'Connected' : 'Re-synced'} {state.result.name}: {state.result.teams} teams.</p>
          {state.result.my_team_id == null && <p className="mt-1 text-muted">Pick your team on My Team.</p>}
          {state.result.unsupported.length > 0 && <p className="mt-1 text-gold">Not scored yet: {state.result.unsupported.join(', ')}.</p>}
          {state.result.unmapped_players > 0 && <p className="mt-1 text-muted">{state.result.unmapped_players} rostered player{state.result.unmapped_players === 1 ? '' : 's'} couldn't be matched and are left out.</p>}
          {state.result.notes.map((n) => <p key={n} className="mt-1 text-muted">{n}</p>)}
          <Link to="/team" className="mt-2 inline-block font-bold text-accent">Open My Team →</Link>
        </div>
      )}
    </div>
  )
}

function FantraxPanel({ color }: { color: string }) {
  const [v, setV] = useState('')
  const leagueId = parseFantraxLeagueId(v)
  return (
    <div className="space-y-4">
      <Steps title="Fantrax">
        <li>Your league will need to be public.</li>
      </Steps>
      <IdInput
        id="fantrax-league" label="Fantrax league link or ID" value={v} onChange={setV} placeholder="fantrax.com/fantasy/league/…"
        check={v ? (leagueId ? { ok: true, text: `League ID ${leagueId}` } : { ok: false, text: 'No league ID found in that link' }) : null}
      />
      <Soon color={color}>{null}</Soon>
    </div>
  )
}

const chip = (on: boolean) =>
  `rounded-full border px-3.5 py-1.5 text-sm font-semibold transition ${on ? 'border-accent bg-accent-soft text-accent' : 'border-line text-muted hover:text-ink'}`

function CatsEditor({ cats, onChange }: { cats: Cat[]; onChange: (c: Cat[]) => void }) {
  const same = (a: Cat[]) => a.length === cats.length && a.every((c) => cats.includes(c))
  const toggle = (c: Cat) => {
    if (cats.includes(c)) {
      if (cats.length > 1) onChange(cats.filter((x) => x !== c))
    } else onChange(orderCats([...cats, c]))
  }
  return (
    <div className="space-y-4">
      <div>
        <div className="mb-2 text-xs font-bold uppercase tracking-widest text-muted">Presets</div>
        <div className="flex flex-wrap gap-2">
          {CAT_PRESETS.map((p) => (
            <button key={p.id} onClick={() => onChange(p.cats)} className={chip(same(p.cats))}>{p.label}</button>
          ))}
        </div>
      </div>
      <div>
        <div className="mb-2 flex items-baseline justify-between">
          <span className="text-xs font-bold uppercase tracking-widest text-muted">Categories</span>
          <span className="num text-xs text-faint">{cats.length} selected</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {ALL_CATS.map((c) => (
            <button key={c} onClick={() => toggle(c)} aria-pressed={cats.includes(c)} className={chip(cats.includes(c))}>
              {CAT_LABEL[c]}
            </button>
          ))}
          {PENDING_CATS.map((c) => (
            <span key={c} title="Needs a live stats feed" className="cursor-not-allowed rounded-full border border-dashed border-line px-3.5 py-1.5 text-sm font-semibold text-faint/60">
              {c}
            </span>
          ))}
        </div>
        <p className="mt-2 text-xs text-faint">Dashed: not available yet. TO: fewer is better.</p>
      </div>
    </div>
  )
}

function PointsEditor({ weights, onChange }: { weights: Record<PtsStat, number>; onChange: (w: Record<PtsStat, number>) => void }) {
  const set = (k: PtsStat, v: number) => onChange({ ...weights, [k]: Math.round(v * 100) / 100 })
  return (
    <div className="space-y-4">
      <div>
        <div className="mb-2 text-xs font-bold uppercase tracking-widest text-muted">Presets</div>
        <div className="flex flex-wrap gap-2">
          {POINT_PRESETS.map((p) => {
            const on = PTS_STATS.every((s) => p.weights[s] === weights[s])
            return <button key={p.id} onClick={() => onChange(p.weights)} className={chip(on)}>{p.label}</button>
          })}
        </div>
      </div>
      <div>
        <div className="mb-2 text-xs font-bold uppercase tracking-widest text-muted">Points per stat</div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {PTS_STATS.map((k) => (
            <div key={k} className="flex items-center gap-2 rounded-xl bg-white/[0.03] p-2">
              <span className="w-10 text-xs font-bold text-muted">{PTS_LABEL[k]}</span>
              <button onClick={() => set(k, weights[k] - 0.5)} aria-label={`Lower ${PTS_LABEL[k]}`} className="grid size-7 shrink-0 place-items-center rounded-lg border border-line text-muted hover:text-ink">−</button>
              <PointsInput
                value={weights[k]}
                onChange={(v) => set(k, v)}
                label={`${PTS_LABEL[k]} points`}
              />
              <button onClick={() => set(k, weights[k] + 0.5)} aria-label={`Raise ${PTS_LABEL[k]}`} className="grid size-7 shrink-0 place-items-center rounded-lg border border-line text-muted hover:text-ink">+</button>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

const sameConfig = (a: { scoring: string; cats: string[]; weights: Record<string, number> }, l: { scoring: string; cats: Cat[]; weights: Record<PtsStat, number> }) =>
  a.scoring === l.scoring &&
  (a.scoring === 'cats'
    ? a.cats.length === l.cats.length && a.cats.every((c) => l.cats.includes(c as Cat))
    : PTS_STATS.every((k) => (a.weights[k] ?? 0) === l.weights[k]))

/** Save the current scoring as a named configuration, or load / delete one. Kept on the server under an anonymous
 * cookie, so they come back when you return in this browser. */
function SavedConfigs() {
  const { manualLeague: league, setLeague } = useSettings()
  const [list, setList] = useState<SavedConfig[] | null>(null)
  const [name, setName] = useState('')
  const [status, setStatus] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const ctl = new AbortController()
    fetchSavedConfigs(ctl.signal).then((r) => setList(r.configs)).catch(() => setList([]))
    return () => ctl.abort()
  }, [])

  const current = list?.find((c) => sameConfig(c.config, league))

  const save = async () => {
    const n = name.trim()
    if (!n) return
    setBusy(true)
    setStatus(null)
    try {
      const saved = await saveConfig(n, { scoring: league.scoring, cats: league.cats, weights: league.weights })
      setList((l) => [...(l ?? []).filter((c) => c.id !== saved.id), saved].sort((a, b) => a.name.localeCompare(b.name)))
      setName('')
      setStatus({ kind: 'ok', text: `Saved "${saved.name}".` })
    } catch (e) {
      setStatus({ kind: 'error', text: (e as Error).message })
    } finally {
      setBusy(false)
    }
  }

  const load = (c: SavedConfig) => {
    setLeague({ ...league, scoring: c.config.scoring, cats: orderCats(c.config.cats as Cat[]),
                weights: { ...league.weights, ...c.config.weights } as Record<PtsStat, number>, source: 'manual', name: undefined })
    activateConfig(c.id).catch(() => {})
    setStatus({ kind: 'ok', text: `Loaded "${c.name}".` })
  }

  const remove = async (c: SavedConfig) => {
    try {
      await deleteConfig(c.id)
      setList((l) => (l ?? []).filter((x) => x.id !== c.id))
    } catch (e) {
      setStatus({ kind: 'error', text: (e as Error).message })
    }
  }

  return (
    <Card className="space-y-4 p-5">
      <div>
        <h2 className="font-display text-xl font-bold uppercase">Saved scoring</h2>
        <p className="mt-1 text-sm text-muted">Save your scoring to switch back to it later.</p>
      </div>

      <div className="flex flex-col gap-2 sm:flex-row">
        <label className="sr-only" htmlFor="config-name">Configuration name</label>
        <input
          id="config-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && save()}
          maxLength={40}
          placeholder={current ? `Saved as "${current.name}"` : 'Name this setup, e.g. "Work league"'}
          className="flex-1 rounded-xl border border-line bg-panel px-3.5 py-2.5 text-sm placeholder:text-faint focus:border-accent focus:outline-none"
        />
        <button onClick={save} disabled={busy || !name.trim()}
          className="rounded-xl bg-accent px-5 py-2.5 text-sm font-bold text-black disabled:cursor-not-allowed disabled:opacity-40">
          {busy ? 'Saving…' : `Save current ${leagueLabel(league)}`}
        </button>
      </div>
      {status && <p className={`text-xs ${status.kind === 'ok' ? 'text-up' : 'text-down'}`}>{status.text}</p>}

      {list === null ? (
        <p className="text-sm text-faint">Loading…</p>
      ) : list.length === 0 ? (
        <p className="text-sm text-faint">Nothing saved yet.</p>
      ) : (
        <ul className="divide-y divide-line/60">
          {list.map((c) => {
            const active = c === current
            return (
              <li key={c.id} className="flex items-center gap-3 py-2.5">
                <div className="min-w-0 flex-1">
                  <div className={`truncate font-semibold ${active ? 'text-accent' : ''}`}>{c.name}</div>
                  <div className="truncate text-xs text-muted">
                    {c.config.scoring === 'cats'
                      ? c.config.cats.map((k) => CAT_LABEL[k as Cat] ?? k).join(' · ')
                      : PTS_STATS.filter((k) => c.config.weights[k]).map((k) => `${PTS_LABEL[k]} ${c.config.weights[k]}`).join(' · ')}
                  </div>
                </div>
                {active ? (
                  <span className="text-xs font-semibold text-accent">In use</span>
                ) : (
                  <button onClick={() => load(c)} className="rounded-lg border border-line px-3 py-1 text-xs font-bold text-muted hover:border-accent hover:text-ink">Load</button>
                )}
                <button onClick={() => remove(c)} aria-label={`Delete ${c.name}`} className="grid size-7 place-items-center rounded-full text-muted hover:bg-down/15 hover:text-down">✕</button>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

/** A point-value box that edits as text: typing replaces a selected value, leading zeros are dropped ("05" → "5",
 * "0.5" stays), and partial input like "-" or "1." is allowed mid-typing. The number is committed as you type and
 * the text is tidied on blur. (A controlled type="number" input can't do this: React treats "05" and 5 as equal
 * and never rewrites the text, so the zero stays.) */
function PointsInput({ value, onChange, label }: { value: number; onChange: (v: number) => void; label: string }) {
  const [draft, setDraft] = useState<string | null>(null) // non-null while focused
  const shown = draft ?? String(value)

  const normalize = (raw: string) => {
    let t = raw.replace(/[^0-9.-]/g, '')
    t = t.replace(/(?!^)-/g, '') // minus only at the start
    const dot = t.indexOf('.')
    if (dot !== -1) t = t.slice(0, dot + 1) + t.slice(dot + 1).replace(/\./g, '') // one decimal point
    return t.replace(/^(-?)0+(?=\d)/, '$1') // "05" → "5", "-05" → "-5", "0.5" unchanged
  }

  return (
    <input
      type="text"
      inputMode="decimal"
      value={shown}
      aria-label={label}
      onFocus={(e) => {
        setDraft(String(value))
        e.currentTarget.select() // typing replaces the old value
      }}
      onChange={(e) => {
        const t = normalize(e.target.value)
        setDraft(t)
        const v = parseFloat(t)
        if (isFinite(v)) onChange(v)
        else if (t === '' || t === '-') onChange(0)
      }}
      onBlur={() => setDraft(null)}
      onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
      className={`num w-full min-w-0 rounded-lg border border-line bg-panel px-1 py-1 text-center text-sm font-semibold focus:border-accent focus:outline-none ${value < 0 ? 'text-down' : value > 0 ? 'text-ink' : 'text-faint'}`}
    />
  )
}
