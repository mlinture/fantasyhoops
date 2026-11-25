import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { VALUE_SOURCES, type Format, type Mode, type Ranked, type ValueSource } from './values'
import { DEFAULT_LEAGUE, sanitizeLeague, type LeagueConfig } from './league'
import { fetchLeague, fetchLeagues, fetchRankings, fetchSavedConfigs, rankingsUrl, scoringQuery, type LeagueDetail, type LeagueSummary, type RankingsResponse } from './api'

interface Settings {
  format: Format
  league: LeagueConfig
  valueSource: ValueSource
  mode: Mode
  setFormat: (f: Format) => void
  setLeague: (l: LeagueConfig) => void
  setValueSource: (s: ValueSource) => void
  setMode: (m: Mode) => void
  leagueId: number | null
  setLeagueId: (id: number) => void
  myTeamId: number | null // the team that's "yours" in the selected league (no accounts yet: remembered per browser)
  setMyTeamId: (id: number) => void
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
  leagueVersion: number // bumps whenever league data is (re)loaded, so pages can refetch derived data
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
  return { ...DEFAULT_LEAGUE, scoring: read('fh.scoring') === 'points' ? 'points' : 'cats' }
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
  const url = rankingsUrl(format, league, valueSource, mode)
  const [data, setData] = useState<Data>({ rankings: null, loading: true, error: null, leagues: null, leagueDetail: null, leagueVersion: 0 })
  useEffect(() => {
    const ctl = new AbortController()
    setData((d) => ({ ...d, loading: true }))
    fetchRankings(url, ctl.signal)
      .then((rankings) => setData((d) => ({ ...d, rankings, loading: false, error: null })))
      .catch((e: Error) => {
        if (e.name !== 'AbortError') setData((d) => ({ ...d, loading: false, error: e.message }))
      })
    return () => ctl.abort()
  }, [url])
  // Leagues: the list, then the selected one (defaults to the first). Reloaded when projections refresh.
  const asOf = data.rankings?.data_as_of
  useEffect(() => {
    const ctl = new AbortController()
    fetchLeagues(ctl.signal)
      .then((leagues) => setData((d) => ({ ...d, leagues })))
      .catch(() => setData((d) => ({ ...d, leagues: [] })))
    return () => ctl.abort()
  }, [asOf, leagueReload])
  const sq = scoringQuery(league) // the sample league follows your scoring; changing it reloads league data
  const activeLeagueId = data.leagues?.some((l) => l.league_id === leagueId) ? leagueId : (data.leagues?.[0]?.league_id ?? null)
  useEffect(() => {
    if (activeLeagueId == null) return
    const ctl = new AbortController()
    fetchLeague(activeLeagueId, sq, ctl.signal)
      .then((leagueDetail) => setData((d) => ({ ...d, leagueDetail, leagueVersion: d.leagueVersion + 1 })))
      .catch(() => { /* league pages show their own empty state */ })
    return () => ctl.abort()
  }, [activeLeagueId, asOf, leagueReload, sq])

  const detail = data.leagueDetail?.league_id === activeLeagueId ? data.leagueDetail : null
  const savedTeam = activeLeagueId != null ? myTeams[String(activeLeagueId)] : undefined
  const myTeamId = detail
    ? (detail.teams.find((t) => t.team_id === savedTeam)?.team_id ?? detail.source?.my_team_id ?? detail.teams.find((t) => t.name === 'Your Team')?.team_id ?? detail.teams[0]?.team_id ?? null)
    : null

  const settings: Settings = {
    format, league, valueSource, mode, setFormat, setLeague, setValueSource, setMode,
    leagueId: activeLeagueId,
    setLeagueId,
    myTeamId,
    setMyTeamId: (id: number) => activeLeagueId != null && setMyTeams((m) => ({ ...m, [String(activeLeagueId)]: id })),
    reloadLeague: () => setLeagueReload((n) => n + 1),
    adoptLeague: (id: number, teamId: number | null) => {
      setLeagueId(id)
      if (teamId != null) setMyTeams((m) => ({ ...m, [String(id)]: teamId }))
      setLeagueReload((n) => n + 1)
    },
  }

  return (
    <Ctx.Provider value={settings}>
      <DataCtx.Provider value={data}>{children}</DataCtx.Provider>
    </Ctx.Provider>
  )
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
