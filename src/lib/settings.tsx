import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { cacheGet, cacheSet } from './cache'
import { VALUE_SOURCES, type Format, type Mode, type Ranked, type ValueSource } from './values'
import { ALL_CATS, DEFAULT_LEAGUE, PTS_STATS, ZERO_WEIGHTS, orderCats, sanitizeLeague, type Cat, type LeagueConfig } from './league'
import { fetchLeague, fetchLeagues, fetchMeta, fetchPrefs, fetchRankings, fetchSavedConfigs, rankingsUrl, savePrefs, scoringQuery, type LeagueDetail, type LeagueSummary, type RankingsResponse } from './api'

interface Settings {
  format: Format
  /** The scoring in effect: the selected league's own when it's synced from a platform, else `manualLeague`. */
  league: LeagueConfig
  /** The League-page settings: used until a league is imported (ESPN points by default). */
  manualLeague: LeagueConfig
  /** The selected league when it's synced (values follow its own settings), else null. */
  scoringLeagueId: number | null
  valueSource: ValueSource
  mode: Mode
  setFormat: (f: Format) => void
  setLeague: (l: LeagueConfig) => void // sets the League-page (manual) settings
  setValueSource: (s: ValueSource) => void
  setMode: (m: Mode) => void
  leagueId: number | null
  setLeagueId: (id: number) => void
  myTeamId: number | null // the team that's "yours" in the selected league (no accounts yet: remembered per browser)
  setMyTeamId: (id: number) => void
  myTeams: Record<string, number> // league id -> your team, as picked
  reloadLeague: () => void
  /** Switch to a (newly synced) league, optionally with your team in it, and reload the league list. */
  adoptLeague: (id: number, teamId: number | null) => void
}

interface Data {
  rankings: RankingsResponse | null
  loading: boolean
  error: string | null
  leagues: LeagueSummary[] | null
  leagueDetail: LeagueDetail | null
  /** What derived league data (strength, waivers, power) depends on: projection run + rosters + today. null until
   * the projection run is known. Content-based, so a cached panel for the same key is still exact after a reload. */
  leagueVersion: string | null
  /** A different league was just picked and its data is still loading. */
  switching: boolean
}

const Ctx = createContext<Settings | null>(null)
const DataCtx = createContext<Data | null>(null)

function read(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function hashString(s: string): string {
  let h = 5381
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0
  return (h >>> 0).toString(36)
}

function loadLeague(): LeagueConfig {
  const raw = read('fh.league')
  if (raw) {
    try {
      return sanitizeLeague(JSON.parse(raw))
    } catch {
      /* fall through */
    }
  }
  // Migrate the old scoring toggle
  return { ...DEFAULT_LEAGUE, scoring: read('fh.scoring') === 'cats' ? 'cats' : 'points' }
}

function loadSource(): ValueSource {
  const raw = read('fh.valueSource')
  return VALUE_SOURCES.find((s) => s.id === raw)?.id ?? 'model'
}

export function SettingsProvider({ children }: { children: ReactNode }) {
  // Defaults: Redraft, Rest of season. The ".v2" keys drop choices that were only ever the old defaults being
  // auto-saved (every visit wrote them), so existing browsers pick up the new defaults once.
  const [format, setFormat] = useState<Format>(() => (read('fh.format.v2') === 'dynasty' ? 'dynasty' : 'redraft'))
  const [league, setLeague] = useState<LeagueConfig>(loadLeague)
  // Captured before the save effect below writes anything: did this browser have scoring settings of its own?
  const [hadLocalLeague] = useState(() => read('fh.league') !== null)
  // A browser without local settings (cleared storage, but the visitor cookie survived) gets back the scoring
  // configuration it last saved or loaded on the server.
  useEffect(() => {
    if (hadLocalLeague) return
    const ctl = new AbortController()
    fetchSavedConfigs(ctl.signal)
      .then(({ configs, active_id }) => {
        const active = configs.find((c) => c.id === active_id)
        if (active) setLeague(sanitizeLeague({ ...active.config, source: 'manual' }))
      })
      .catch(() => { /* offline or no saved configs: keep defaults */ })
    return () => ctl.abort()
  }, [hadLocalLeague])
  const [valueSource, setValueSource] = useState<ValueSource>(loadSource)
  const [mode, setMode] = useState<Mode>(() => (read('fh.mode.v2') === 'per_game' ? 'per_game' : 'total'))
  const [leagueId, setLeagueId] = useState<number | null>(() => Number(read('fh.leagueId')) || null)
  const [myTeams, setMyTeams] = useState<Record<string, number>>(() => {
    try {
      return JSON.parse(read('fh.myTeams') ?? '{}')
    } catch {
      return {}
    }
  })
  // The pick is kept in this browser and on the server (by the visitor cookie), so it survives cleared storage.
  const [hadLocalLeagueId] = useState(() => read('fh.leagueId') !== null)
  useEffect(() => {
    const ctl = new AbortController()
    fetchPrefs(ctl.signal)
      .then((p) => {
        if (!hadLocalLeagueId && p.league_id) setLeagueId(p.league_id)
        if (p.my_teams) setMyTeams((m) => ({ ...p.my_teams, ...m }))
      })
      .catch(() => { /* offline: local copy only */ })
    return () => ctl.abort()
  }, [hadLocalLeagueId])
  const pickLeague = (id: number) => {
    setLeagueId(id)
    savePrefs({ league_id: id }).catch(() => {})
  }
  const pickTeam = (leagueKey: number, teamId: number) =>
    setMyTeams((m) => {
      const next = { ...m, [String(leagueKey)]: teamId }
      savePrefs({ my_teams: next }).catch(() => {})
      return next
    })
  const [leagueReload, setLeagueReload] = useState(0)
  useEffect(() => {
    try {
      localStorage.setItem('fh.format.v2', format)
      localStorage.setItem('fh.league', JSON.stringify(league))
      localStorage.setItem('fh.valueSource', valueSource)
      localStorage.setItem('fh.mode.v2', mode)
      if (leagueId) localStorage.setItem('fh.leagueId', String(leagueId))
      localStorage.setItem('fh.myTeams', JSON.stringify(myTeams))
    } catch {
      /* storage unavailable */
    }
  }, [format, league, valueSource, mode, leagueId, myTeams])

  // Rankings come from the backend engine; refetch whenever a setting changes, keeping the last good data on screen.
  // Rankings, the league list and league rosters are also kept in this browser (D69): a visit shows the last copy at
  // once and refreshes it in the background, instead of waiting on the network for every panel.
  const sq = scoringQuery(league)
  const [base, setBase] = useState<Omit<Data, 'leagueVersion' | 'switching'> & { rankingsFor: string | null }>(() => {
    const cached = cacheGet<{ url: string; data: RankingsResponse }>('rankings')
    const leagues = cacheGet<LeagueSummary[]>('leagues')
    const lid = Number(read('fh.leagueId')) || leagues?.[0]?.league_id
    const synced = leagues?.find((l) => l.league_id === lid)?.source ? lid ?? null : null
    const url0 = rankingsUrl(format, league, valueSource, mode, synced)
    return {
      rankings: cached?.url === url0 ? cached.data : null, rankingsFor: cached?.url === url0 ? url0 : null, loading: true, error: null, leagues,
      leagueDetail: lid ? cacheGet<LeagueDetail>(`league:${lid}:${sq}`) : null,
    }
  })
  // The selected league; when it's synced from a platform, values follow its own settings (scoring, lock-in, teams,
  // roster size, the platform's positions), not the League-page ones.
  const activeLeagueId = base.leagues?.some((l) => l.league_id === leagueId) ? leagueId : (base.leagues?.[0]?.league_id ?? null)
  const scoringLeagueId = base.leagues?.find((l) => l.league_id === activeLeagueId)?.source ? activeLeagueId : null
  const url = rankingsUrl(format, league, valueSource, mode, scoringLeagueId)
  // The projection run on the server; checked every 2 minutes (and when the tab comes back) with a tiny request.
  const [serverRun, setServerRun] = useState<number | null>(null)
  const runId = base.rankings?.run_id ?? null
  useEffect(() => {
    const ctl = new AbortController()
    // Already fetched this session (e.g. prefetched for another league): show it at once, refresh behind it.
    const seen = cacheGet<RankingsResponse>(`rankings:${url}`)
    setBase((d) => (seen && d.rankingsFor !== url ? { ...d, rankings: seen, rankingsFor: url, loading: true } : { ...d, loading: true }))
    fetchRankings(url, ctl.signal)
      .then((rankings) => {
        setBase((d) => ({ ...d, rankings, rankingsFor: url, loading: false, error: null }))
        cacheSet('rankings', { url, data: rankings })
        cacheSet(`rankings:${url}`, rankings, false)
      })
      .catch((e: Error) => {
        if (e.name !== 'AbortError') setBase((d) => ({ ...d, loading: false, error: e.message }))
      })
    return () => ctl.abort()
  }, [url, serverRun])
  useEffect(() => {
    const check = () => {
      if (document.visibilityState !== 'visible') return
      fetchMeta().then((m) => setServerRun((cur) => (cur === m.run_id ? cur : runId != null && m.run_id === runId ? cur : m.run_id))).catch(() => {})
    }
    const t = window.setInterval(check, 2 * 60_000)
    document.addEventListener('visibilitychange', check)
    return () => { window.clearInterval(t); document.removeEventListener('visibilitychange', check) }
  }, [runId])
  // Leagues: the list, then the selected one (defaults to the first). Loaded right away (not after the rankings),
  // again when projections change, and the rosters every 2 minutes while the page is open.
  useEffect(() => {
    const ctl = new AbortController()
    fetchLeagues(ctl.signal)
      .then((leagues) => {
        setBase((d) => ({ ...d, leagues }))
        cacheSet('leagues', leagues)
      })
      .catch((e: Error) => { if (e.name !== 'AbortError') setBase((d) => ({ ...d, leagues: d.leagues ?? [] })) })
    return () => ctl.abort()
  }, [serverRun, leagueReload])
  const [rosterTick, setRosterTick] = useState(0)
  useEffect(() => {
    const poll = () => { if (document.visibilityState === 'visible') setRosterTick((n) => n + 1) }
    const t = window.setInterval(poll, 2 * 60_000)
    document.addEventListener('visibilitychange', poll)
    return () => { window.clearInterval(t); document.removeEventListener('visibilitychange', poll) }
  }, [])
  useEffect(() => {
    if (activeLeagueId == null) return
    const ctl = new AbortController()
    const key = `league:${activeLeagueId}:${sq}`
    const seen = cacheGet<LeagueDetail>(key)
    if (seen) setBase((d) => (d.leagueDetail?.league_id === activeLeagueId ? d : { ...d, leagueDetail: seen }))
    let retry: number | undefined
    fetchLeague(activeLeagueId, sq, ctl.signal)
      .then((leagueDetail) => {
        setBase((d) => ({ ...d, leagueDetail }))
        cacheSet(key, leagueDetail)
        // The server is re-reading the platform in the background: pick up its result in a few seconds.
        if (leagueDetail.refreshing) retry = window.setTimeout(() => setRosterTick((n) => n + 1), 6000)
      })
      .catch(() => { /* league pages show their own empty state */ })
    return () => { ctl.abort(); window.clearTimeout(retry) }
  }, [activeLeagueId, serverRun, leagueReload, sq, rosterTick])
  // Derived league panels refetch only when rosters or projections actually change (or the day turns over).
  const rosterSig = useMemo(() => (base.leagueDetail ? hashString(JSON.stringify(base.leagueDetail.teams)) : null), [base.leagueDetail])
  const today = new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
  const leagueVersion = runId != null && rosterSig ? `${runId}:${rosterSig}:${today}` : null
  // Only a league change counts as switching (a settings toggle just refreshes in place).
  const leagueOf = (u: string | null) => (u ? new URLSearchParams(u.split('?')[1] ?? '').get('league_id') : null)
  const switching = (base.rankingsFor !== url && leagueOf(base.rankingsFor) !== leagueOf(url)) ||
    (activeLeagueId != null && base.leagueDetail?.league_id !== activeLeagueId)
  const data: Data = { ...base, leagueVersion, switching }

  // Once things settle, fetch the other synced leagues in the background so switching to them is instant.
  const otherLeagues = (base.leagues ?? []).filter((l) => l.league_id !== activeLeagueId).map((l) => l.league_id).join(',')
  useEffect(() => {
    if (switching || !otherLeagues || !base.leagues) return
    const ctl = new AbortController()
    const t = window.setTimeout(async () => {
      for (const l of base.leagues ?? []) {
        if (l.league_id === activeLeagueId || ctl.signal.aborted) continue
        try {
          const key = `league:${l.league_id}:${sq}`
          if (!cacheGet(key)) cacheSet(key, await fetchLeague(l.league_id, sq, ctl.signal))
          const u = rankingsUrl(format, league, valueSource, mode, l.source ? l.league_id : null)
          if (!cacheGet(`rankings:${u}`)) cacheSet(`rankings:${u}`, await fetchRankings(u, ctl.signal), false)
        } catch { /* best effort */ }
      }
    }, 1500)
    return () => { ctl.abort(); window.clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [switching, otherLeagues, format, valueSource, mode, sq, serverRun])

  const detail = base.leagueDetail?.league_id === activeLeagueId ? base.leagueDetail : null
  const savedTeam = activeLeagueId != null ? myTeams[String(activeLeagueId)] : undefined
  const myTeamId = detail
    ? (detail.teams.find((t) => t.team_id === savedTeam)?.team_id ?? detail.source?.my_team_id ?? detail.teams.find((t) => t.name === 'Your Team')?.team_id ?? detail.teams[0]?.team_id ?? null)
    : null

  // The scoring in effect: a synced league's own, read from its settings.
  const effective: LeagueConfig = scoringLeagueId != null && detail ? leagueConfigOf(detail) : league
  const settings: Settings = {
    format, league: effective, manualLeague: league, scoringLeagueId, valueSource, mode, setFormat, setLeague, setValueSource, setMode,
    leagueId: activeLeagueId,
    setLeagueId: pickLeague,
    myTeamId,
    myTeams,
    setMyTeamId: (id: number) => { if (activeLeagueId != null) pickTeam(activeLeagueId, id) },
    reloadLeague: () => setLeagueReload((n) => n + 1),
    adoptLeague: (id: number, teamId: number | null) => {
      pickLeague(id)
      if (teamId != null) pickTeam(id, teamId)
      setLeagueReload((n) => n + 1)
    },
  }

  return (
    <Ctx.Provider value={settings}>
      <DataCtx.Provider value={data}>{children}</DataCtx.Provider>
    </Ctx.Provider>
  )
}

/** A synced league's scoring as a League-page config (display, client-side fantasy points). */
function leagueConfigOf(d: LeagueDetail): LeagueConfig {
  const points = d.scoring_type === 'points'
  return {
    source: d.source?.platform === 'sleeper' ? 'sleeper' : 'espn', name: d.name, scoring: points ? 'points' : 'cats',
    cats: orderCats(d.settings.categories.filter((c): c is Cat => (ALL_CATS as readonly string[]).includes(c))),
    weights: { ...ZERO_WEIGHTS, ...Object.fromEntries(PTS_STATS.map((k) => [k, d.settings.points_weights[k] ?? 0])) },
  }
}

export function useSettings() {
  const s = useContext(Ctx)
  if (!s) throw new Error('useSettings outside SettingsProvider')
  return s
}

export function useData() {
  const d = useContext(DataCtx)
  if (!d) throw new Error('useData outside SettingsProvider')
  return d
}

const EMPTY: Ranked[] = []

/** Rankings under the current settings, from the backend engine. Every page reads values through this. */
export function useRankings(): Ranked[] {
  return useData().rankings?.players ?? EMPTY
}
