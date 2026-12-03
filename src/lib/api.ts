// Thin client for the backend API (Vite proxies /api to the FastAPI server in development; the hosted site's
// proxy function forwards it in production).
import type { LeagueConfig } from './league'
import { PTS_STATS } from './league'
import type { Format, Mode, Ranked, ValueSource } from './values'

export interface RankingsResponse {
  data_as_of: string
  run_id?: number
  as_of_date: string
  history_dates: string[]
  mode: Mode
  players: Ranked[]
}

export interface PlayerDetail {
  data_as_of: string
  projection: { per_game: Record<string, number>; expected_games: number; availability_rate: number; p_plays: number }
  season: { gp: number; min: number; pts: number; reb: number; ast: number; stl: number; blk: number; tpm: number; tov: number; fgp: number | null; ftp: number | null }
  recent_games: {
    date: string; opp: string; home: boolean; min: number; pts: number; reb: number; ast: number; stl: number; blk: number
    tpm: number; tov: number; fgm: number; fga: number; ftm: number; fta: number; dnp: boolean
  }[]
  availability: { status: string; manual_override: string | null; long_term?: 'season' | 'career' | null; note?: string | null }
}

export interface LeagueSummary {
  league_id: number
  name: string
  is_sample?: boolean
  num_teams: number
  scoring_type: 'points' | 'categories_h2h' | 'roto'
  matchup_format: 'each_category' | 'most_categories'
  source?: LeagueSource | null
  lock_in?: boolean
  teams?: { team_id: number; name: string }[]
}

/** Where a synced league comes from (never includes the stored cookies). */
export interface LeagueSource {
  platform: 'espn' | 'sleeper'; league_id: string; year: number | null; synced_at: string; private: boolean
  unsupported: string[]; notes: string[]; unmapped_players: number; my_team_id: number | null
  current_period?: number | null
  acquisition?: { limit: number | null; per: 'day' | 'matchup'; scales_with_days?: boolean; matchup_limits?: Record<string, number | null>; season_limit: number | null; type: string | null; waiver_hours: number | null; budget: number | null } | null
  trade?: { deadline: string | null; veto_votes?: number | null; deadline_week?: number | null } | null
  rules?: {
    lock_in?: boolean // Sleeper lock-in: one locked game per player counts each week
    lineup_lock: string | null; roster_lock: string | null; bench_unlimited: boolean | null; move_limit: number | null
    position_limits: Record<string, number>; games_limits: Record<string, unknown>; playoff_seeding_rule: string | null
    playoff_reseed: boolean | null; divisions: string[]; trade_max: number | null; public: boolean | null
  } | null
}

export interface ActivityItem {
  id: string; kind: 'trade' | 'add' | 'drop' | 'waiver'; status: string; at: string | null; day: number
  teams: { team_id: number; name: string | null }[]
  players: { player_id: string | null; name: string | null; type: string; from_team: number | null; to_team: number | null }[]
  /** Trades: who is winning today, by the trade engine (what undoing it would cost each team). */
  verdict?: { winner: number | null; label: string; unit: string; gains: Record<string, number>; fp_since: Record<string, number> | null } | null
}
export const fetchActivity = (league: number, kind: 'all' | 'trades' | 'moves', signal?: AbortSignal) =>
  get<{ items: ActivityItem[] }>(`/api/leagues/${league}/activity?kind=${kind}`, signal)
export interface ImportResult { league_id: number; name: string; created: boolean; teams: number; my_team_id: number | null; unsupported: string[]; notes: string[]; unmapped_players: number; lock_in?: boolean }
export interface SleeperLeagueChoice { league_id: string; name: string | null; teams: number | null; status: string | null; lock_in: boolean }
export const sleeperLookup = (username: string) =>
  post<{ username: string; leagues: SleeperLeagueChoice[] }>('/api/leagues/import/sleeper/lookup', { username })
export const importSleeperLeague = (league: string, username?: string) =>
  post<ImportResult>('/api/leagues/import/sleeper', { league, username: username || null })
export const importEspnLeague = (league: string, espn_s2?: string, swid?: string) =>
  post<ImportResult>('/api/leagues/import/espn', { league, espn_s2: espn_s2 || null, swid: swid || null })
export const resyncLeague = (leagueId: number) => post<ImportResult>(`/api/leagues/${leagueId}/sync`, {})
export const deleteLeague = (leagueId: number) => send<{ deleted: number }>('DELETE', `/api/leagues/${leagueId}`)
/** Server errors come back as {kind, message}; show the message. */
export const errorMessage = (e: unknown) => {
  const m = (e as Error).message
  try { return (JSON.parse(m) as { message?: string }).message ?? m } catch { return m }
}

export interface LeagueDetail extends LeagueSummary {
  refreshing?: boolean // the server is re-syncing rosters from the platform right now
  settings: {
    categories: string[]
    points_weights: Record<string, number>
    roster_slots: Record<string, number>
    playoff_teams: number
    regular_season_weeks: number
    weekly_games_limit: number | null
  }
  teams: {
    team_id: number; name: string; punted_categories: string[]; roster: { player_id: string; slot: string; platform_slot?: string | null }[]
    logo?: string | null; abbrev?: string | null; owners?: string[]; counts?: { acquisitions: number; drops: number; trades: number } | null
  }[]
  current_week: number | null
  weeks: { number: number; start: string; end: string }[]
  follows_your_scoring?: boolean
}

export interface Record3 { w: number; l: number; t: number }

export interface PowerRankings {
  data_as_of: string
  scoring_type: LeagueSummary['scoring_type']
  matchup_format: LeagueSummary['matchup_format']
  playoff_teams: number
  sims: number
  weights: { record: number; all_play: number; projected: number } // in effect now (record and all-play ramp up)
  configured_weights?: { record: number; all_play: number; projected: number } // full-season values
  regular_season_weeks?: number
  strength_sd_share?: number
  source?: LeagueSource | null
  teams: {
    team_id: number; name: string; power_rank: number; power_score: number; record: Record3; all_play: Record3
    projected_strength: number; exp_cat_wins: number; playoff_pct: number | null; exp_seed: number | null
    exp_final_wins: number | null; seed_dist: number[] | null; points_for: number | null
    parts?: { record_pct: number; all_play_pct: number; projected: number }
    /** The platform's own standings line (synced leagues). */
    platform?: { record: { wins: number; losses: number; ties: number; pointsFor: number; pointsAgainst: number; gamesBack: number } | null; seed: number | null; logo?: string | null; owners?: string[] } | null
  }[]
}

export interface WaiverRow {
  player_id: string; name: string; value: number; nba_team: string | null; injury_status: string
  games_this_week: number; starts_this_week: number; week_gain: number; ros_gain: number; score: number
  /** The next game this week with its projected line (per-game projection × chance to play). */
  next_game?: { date: string; p_play: number; stats: Record<string, number>; fpts: number | null; opp?: GameOpponent | null } | null
  drop: { player_id: string; name: string; value: number; games_this_week: number; injury_status: string }
  signals: {
    min_recent: number | null; min_season: number | null; fp_recent: number | null; fp_season: number | null
    owned: number | null; owned_change: number | null
    opportunity: { player_id: string; name: string; status: string; return: string | null; minutes: number }[]
  }
  reasons: string[]
}
export interface Waivers {
  data_as_of: string
  week: { number: number; start: string; end: string; days_left: number } | null
  unit: string; baseline: number; opponent: string | null; sentiment_available: boolean
  /** The league's own pickup rules and what's left (synced leagues only). */
  adds?: { limit: number | null; per: 'day' | 'matchup'; left_this_week: number | null; left_today: number | null; season_left: number | null; text: string; as_of: string | null; type: string | null; waiver_hours: number | null } | null
  pickups: WaiverRow[]; streamers: WaiverRow[]
  drops: { player_id: string; name: string; value: number; injury_status: string; games_this_week: number; starts_this_week: number; replace_with: string; why: string[] }[]
  /** Out players on the active roster that fit in a free IR slot: move them there instead of dropping anyone. */
  ir_moves?: { player_id: string; name: string; return: string | null }[]
  ir_slots?: number
}
export const fetchWaivers = (league: number, team: number, sq: string, signal?: AbortSignal) =>
  get<Waivers>(`/api/leagues/${league}/teams/${team}/waivers?${sq}`, signal)

export interface Odds { team_id: number; name: string; exp_cat_wins: number; p_win: number; cat_probs: Record<string, number> }

/** One day of a team's week (D70): each player's projected line = per-game projection × chance to play. */
/** Who a player faces in one game, and how much that matchup moves his projection (D72). */
export interface GameOpponent { team: string; home: boolean; change: number }
export interface DailyDay {
  date: string
  players: { player_id: string; name: string; nba_team: string | null; slot: string | null; p_play: number; injury_status: string
    stats: Record<string, number>; fpts: number | null; opp?: GameOpponent | null }[]
  totals: Record<string, number>
  fpts: number | null
}

/** A lock-in week, player by player (D75). `value` = expected locked score; `lock_at` = lock after the next game if
 * it scores at least this (null: it's the last game, which counts as is). */
export interface LockInRow {
  player_id: string; name: string; nba_team: string | null; injury_status: string
  value: number; sd: number; slot: string | null; current: number | null; lock_now: boolean | null; locked: boolean; games_left: number
  next: { date: string; fpts: number; p_play: number; lock_at: number | null; opp?: GameOpponent | null } | null
}

export interface TeamStrength {
  data_as_of: string
  scoring_type: LeagueSummary['scoring_type']
  matchup_format: LeagueSummary['matchup_format']
  team: { team_id: number; name: string }
  week: { number: number; start: string; end: string; projected_from: string; days_played: number }
  projection: { mean: Record<string, number>; sd: Record<string, number>; games: number; ranks: Record<string, number> }
  league_week: Record<string, Record<string, number>>
  opponent: Odds | null
  vs_all: Odds[]
  lineup: { day: string | null; slots: Record<string, string>; expected_starts: Record<string, number> }
  daily?: { me: DailyDay[]; opp: DailyDay[] | null; so_far: { me: Record<string, number> | null; opp: Record<string, number> | null } }
  lockin?: { me: LockInRow[]; opp: LockInRow[] | null; so_far: { me: Record<string, number> | null; opp: Record<string, number> | null } } | null
  season: { record: Record3 | null; all_play: Record3 | null; playoff_pct: number | null; exp_seed: number | null; power_rank: number | null }
}

const RETRY_DELAYS = [1500, 4000] // D74: a server error or dropped connection (e.g. the API restarting) is retried twice

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const t = setTimeout(resolve, ms)
    signal?.addEventListener('abort', () => { clearTimeout(t); reject(new DOMException('Aborted', 'AbortError')) }, { once: true })
  })
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  let r: Response | null = null
  for (let i = 0; ; i++) {
    try {
      r = await fetch(path, { signal })
      if (r.status < 500 || i >= RETRY_DELAYS.length) break
    } catch (e) {
      if ((e as Error).name === 'AbortError' || i >= RETRY_DELAYS.length) throw e
    }
    await wait(RETRY_DELAYS[i], signal)
  }
  if (!r.ok) {
    let detail = ''
    try {
      detail = (await r.json()).detail ?? ''
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `HTTP ${r.status}`)
  }
  return r.json() as Promise<T>
}

/** With `leagueId` (a synced league) players are valued under that league's own settings and platform positions;
 * otherwise under the League-page scoring. */
export function rankingsUrl(format: Format, league: LeagueConfig, source: ValueSource, mode: Mode, leagueId: number | null = null): string {
  if (leagueId != null) return `/api/rankings?${new URLSearchParams({ format, source, mode, league_id: String(leagueId) })}`
  const q = new URLSearchParams({ format, source, scoring: league.scoring, mode, cats: league.cats.join(',') })
  // Weights always go along: points leagues score by them, and cats leagues still show FP/G.
  q.set('weights', JSON.stringify(Object.fromEntries(PTS_STATS.map((k) => [k, league.weights[k]]))))
  return `/api/rankings?${q}`
}

export const fetchRankings = (url: string, signal?: AbortSignal) => get<RankingsResponse>(url, signal)
export const fetchPlayer = (id: string, signal?: AbortSignal) => get<PlayerDetail>(`/api/players/${encodeURIComponent(id)}`, signal)
export const fetchLeagues = (signal?: AbortSignal) => get<LeagueSummary[]>('/api/leagues', signal)
/** Your League-page scoring as query parameters. The sample league follows it; real leagues ignore it. */
export function scoringQuery(l: LeagueConfig): string {
  const q = new URLSearchParams({ scoring: l.scoring, cats: l.cats.join(',') })
  q.set('weights', JSON.stringify(Object.fromEntries(PTS_STATS.map((k) => [k, l.weights[k]]))))
  return q.toString()
}
export const scoringBody = (l: LeagueConfig) => ({ scoring: l.scoring, cats: l.cats, weights: Object.fromEntries(PTS_STATS.map((k) => [k, l.weights[k]])) })

export const fetchLeague = (id: number, sq: string, signal?: AbortSignal) => get<LeagueDetail>(`/api/leagues/${id}?${sq}`, signal)
export const fetchPowerRankings = (id: number, sq: string, signal?: AbortSignal) => get<PowerRankings>(`/api/leagues/${id}/power-rankings?${sq}`, signal)
export const fetchTeamStrength = (league: number, team: number, sq: string, signal?: AbortSignal) =>
  get<TeamStrength>(`/api/leagues/${league}/teams/${team}/strength?${sq}`, signal)

/** "Updated Nov 22, 3:04 AM" in the viewer's time zone. */
export function formatAsOf(iso: string): string {
  const d = new Date(iso)
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}


// ---------------------------------------------------------------- trades (Phase 4)

export interface TradeItemIn { from_team: number; to_team: number; player_id: number }
export interface NamedPlayer { player_id: string; name: string }

export interface TeamTradeOutcome {
  team_id: number; name: string
  strength_before: number; strength_after: number; delta: number
  playoff_before: number | null; playoff_after: number | null
  categories: Record<string, { weekly_before: number; weekly_after: number; p_win_before: number; p_win_after: number }>
  punts: string[]; punts_detected: string[]
  sent: NamedPlayer[]; received: NamedPlayer[]; forced_drops: NamedPlayer[]; pickups: NamedPlayer[]
}

export interface TradeEvaluation {
  valid: boolean
  errors?: string[]
  teams?: Record<string, TeamTradeOutcome>
  flags?: { kind: string; message: string; team_id?: number }[]
  summary?: string[]
  /** Would the managers agree? The team getting the best player has to pay for him (D57). */
  market?: { realistic: boolean; star: string; star_team: number; gives: number; gets: number; waiver_level: number; message: string } | null
  data_as_of?: string
  scoring_type?: LeagueSummary['scoring_type']
  unit?: string
  hypothetical?: { player_id: string; name: string | null; assumed_on: number; really_on: number | null }[]
  scale?: number
}

export interface Suggestion {
  partner_id: number; partner: string; give: NamedPlayer[]; get: NamedPlayer[]
  gain_me: number; gain_them: number; summary: string[]
}

export interface TradeRecord {
  trade_id: number; league_id: number; status: string
  proposer_team_id: number; counterparty_team_id: number
  items: { from_team: number; to_team: number; player_id: string; name: string | null }[]
  message: string | null; flags: { kind: string; message: string }[]; summary: string[]
  proposed_at: string | null; expires_at: string | null; accepted_at: string | null; review_ends_at: string | null; processed_at: string | null
  votes: { veto: number; approve: number }
  audit: { from: string | null; to: string; actor_team_id: number | null; role: string; reason: string | null; at: string }[]
}

export interface NotificationRow { id: number; kind: string; message: string; trade_id: number | null; created_at: string; read: boolean }

// Every write carries this header. Other sites can't add it (no CORS), so they can't post here in a visitor's name.
const CLIENT = { 'X-FH-Client': 'web' }

async function post<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...CLIENT }, body: JSON.stringify(body), signal })
  if (!r.ok) {
    let detail = ''
    try {
      const j = await r.json()
      detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `HTTP ${r.status}`)
  }
  return r.json() as Promise<T>
}

export const evaluateTrade = (league_id: number, items: TradeItemIn[], scoring: ReturnType<typeof scoringBody>, signal?: AbortSignal, hypothetical = false) =>
  post<TradeEvaluation>('/api/trades/evaluate', { league_id, items, scoring, hypothetical }, signal)
export interface BalanceSuggestion { player_id: string; name: string; from_team: number; to_team: number; deltas: Record<string, number>; gap_after: number }
export const balanceTrade = (league_id: number, items: TradeItemIn[], scoring: ReturnType<typeof scoringBody>, hypothetical: boolean, signal?: AbortSignal) =>
  post<{ scale: number; gap: number | null; suggestions: BalanceSuggestion[] }>('/api/trades/balance', { league_id, items, scoring, hypothetical }, signal)
export const fetchSuggestions = (league: number, team: number, sq: string, signal?: AbortSignal) =>
  get<{ unit: string; suggestions: Suggestion[] }>(`/api/leagues/${league}/teams/${team}/trade-suggestions?${sq}`, signal)

// ---------------------------------------------------------------- live & health (Phase 5)

export interface LiveMatchups {
  data_as_of: string | null; week: number | null; keys: string[]
  matchups: { a: { team_id: number; name: string; now: Record<string, number>; projected: Record<string, number> }
              b: { team_id: number; name: string; now: Record<string, number>; projected: Record<string, number> }
              leading: { a: number; b: number; ties: number } }[]
}
export const fetchLiveMatchups = (league: number, sq: string, signal?: AbortSignal) => get<LiveMatchups>(`/api/leagues/${league}/live-matchups?${sq}`, signal)

export interface LiveGames { data_as_of: string | null; date: string; games: { game_id: number; home: string; away: string; start: string | null; status: string; home_score: number | null; away_score: number | null; detail: string | null }[] }
export const fetchLiveGames = (signal?: AbortSignal) => get<LiveGames>('/api/live/games', signal)

export interface Health {
  data_as_of: string | null
  jobs: Record<string, { status: string; rows: number; source: string | null; started_at: string; finished_at: string | null; message: string | null }>
  recent_alerts: { job: string; status: string; source: string | null; at: string; message: string | null; resolved?: boolean }[]
  events_pending: number
  reconciliation_diffs: number
  id_mapping: { active_players: number; active_with_prior_season: number; auto_mapped: number; coverage: number | null; open_reviews: number; unmatched_history?: number }
}
export const fetchHealth = (signal?: AbortSignal) => get<Health>('/api/admin/ingestion-health', signal)

// ---------------------------------------------------------------- saved scoring configurations (cookie-backed)

export interface ScoringConfig { scoring: 'cats' | 'points'; cats: string[]; weights: Record<string, number> }
export interface SavedConfig { id: number; name: string; config: ScoringConfig; updated_at: string }

async function send<T>(method: 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method, credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json', ...CLIENT } : CLIENT,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) {
    let detail = ''
    try {
      const j = await r.json()
      detail = typeof j.detail === 'string' ? j.detail : Array.isArray(j.detail) ? j.detail.map((d: { msg: string }) => d.msg).join('; ') : ''
    } catch {
      /* not JSON */
    }
    throw new Error(detail || `HTTP ${r.status}`)
  }
  return r.json() as Promise<T>
}

export const fetchSavedConfigs = (signal?: AbortSignal) =>
  get<{ configs: SavedConfig[]; active_id: number | null }>('/api/me/scoring-configs', signal)
export const saveConfig = (name: string, config: ScoringConfig) => send<SavedConfig>('POST', '/api/me/scoring-configs', { name, config })
export const activateConfig = (id: number) => send<SavedConfig>('POST', `/api/me/scoring-configs/${id}/activate`)
export interface Prefs { league_id: number | null; my_teams: Record<string, number> }
export const fetchPrefs = (signal?: AbortSignal) => get<Prefs>('/api/me/prefs', signal)
export const savePrefs = (p: Partial<Prefs>) => send<Prefs>('PUT', '/api/me/prefs', p)
export const deleteConfig = (id: number) => send<{ deleted: number }>('DELETE', `/api/me/scoring-configs/${id}`)


// ---------------------------------------------------------------- value breakdown

export interface StatLine {
  gp: number; min: number; pts: number; reb: number; ast: number; stl: number; blk: number; tpm: number; tov: number
  fgp: number | null; ftp: number | null; fpts: number; fgm?: number; fga?: number; ftm?: number; fta?: number
  z?: Record<string, number>
}

export interface SentimentTake { stance: string; conviction: string; horizon: string; why: string; episode: string; url: string; date: string }
export interface ValueBreakdown {
  data_as_of: string
  settings: { format: Format; source: string; source_label: string; scoring: 'cats' | 'points'; cats: string[]; mode: Mode }
  inputs: {
    season: StatLine | null; recent: StatLine | null; prior: StatLine | null; projected: Omit<StatLine, 'gp'>
    blend: { season_minutes: number; weight_season: Record<string, number>; recent_weight: number; recent_weight_minutes: number; recent_games: number; has_prior: boolean }
  }
  score: { parts: ({ stat: string; per_game: number; points_each: number; points: number } | { cat: string; z: number })[]; per_game_score: number; replacement_per_game: number; pool_size: number }
  availability: { rate: number; injury_status: string; expected_return: string | null; games_out: number | null; missed_share: number | null; multiplier: number; adjusted_score: number; source: Record<string, number> }
  per_game_scale: Scale
  sentiment: { score: number; points: number; max_points: number; summary?: SentimentSummary | null }
  role?: {
    minutes?: {
      ramp?: { missed: number; games_back: number; before: number; last3: number; blend: number; projected: number }
      role?: { change: 'promoted' | 'demoted'; starts_last5: number; start_share_before: number; last5: number; from: number; projected: number }
      starts?: { season: number; games: number; last5: number }
    }
    usage?: { season: number | null; recent: number | null; multiplier?: number }
  }
  total: { expected_games: number; projected_games: number; games_weight: number; total_score: number; replacement_total: number; vorp_total: number; floor: number; scale: Scale }
  result: { value: number; rank: number; tier: number }
}
export interface Scale { score: number; pool_low: number; pool_high: number; scaled: number; final: number; age_mult?: number; youth_bonus?: number; dynasty_score?: number; dynasty_low?: number; dynasty_high?: number }

export function breakdownUrl(id: string, format: Format, league: LeagueConfig, source: ValueSource, mode: Mode, leagueId: number | null = null): string {
  const q = new URLSearchParams({ format, source, mode })
  if (leagueId != null) q.set('league_id', String(leagueId))
  return `/api/players/${encodeURIComponent(id)}/value-breakdown?${q}&${scoringQuery(league)}`
}
export const fetchBreakdown = (url: string, signal?: AbortSignal) => get<ValueBreakdown>(url, signal)

// ---------------------------------------------------------------- risers & fallers

export interface MoverReason { kind: 'injury' | 'minutes' | 'role' | 'usage' | 'stats' | 'games' | 'played'; good: boolean; text: string }
export interface Mover {
  player: Ranked['player']
  value: number; value_then: number; change: number
  rank: number; rank_then: number
  fpts: number; fpts_then: number
  drivers: { stat: string; from: number; to: number; effect: number; unit: 'FP' | 'z' }[]
  reasons: MoverReason[]
  window: StatLine | null
  before: StatLine | null
  ownerTeamId?: number | null
}
export interface MoversResponse {
  as_of_date: string; data_as_of: string; since?: string; weeks: number | null; available_weeks: number[]
  mode?: Mode; pool?: number; risers: Mover[]; fallers: Mover[]; note?: string
}
/** Risers and fallers under the same settings as the rankings, over `weeks` weeks. */
export function moversUrl(format: Format, league: LeagueConfig, source: ValueSource, mode: Mode, weeks: number, limit: number, leagueId: number | null): string {
  const base = rankingsUrl(format, league, source, mode).replace('/api/rankings?', '') // league_id below: a real league's own settings
  const q = new URLSearchParams(base)
  q.set('weeks', String(weeks))
  q.set('limit', String(limit))
  if (leagueId != null) q.set('league_id', String(leagueId))
  return `/api/movers?${q}`
}
export const fetchMovers = (url: string, signal?: AbortSignal) => get<MoversResponse>(url, signal)

/** One objective line summarizing recent fantasy coverage of a player (no individual takes, no hosts; D52). */
export interface SentimentSummary {
  text: string; lean: 'positive' | 'negative' | 'mixed'; conviction: string | null; horizon: string | null
  takes: number; from: string; to: string; written: boolean
}

// ---------------------------------------------------------------- player status flags (D62)

export interface StatusFlag {
  id: number; player_id: string; name: string; team: string | null; source: 'espn_news' | 'locked_on'
  kind: 'career' | 'season' | 'suspended' | 'waived' | 'traded'; headline: string; detail: string | null; url: string | null
  published_at: string | null; status: 'pending' | 'confirmed' | 'dismissed'; override: string | null
}
export const fetchStatusFlags = (status: 'pending' | 'confirmed' | 'dismissed' | 'all' = 'pending', signal?: AbortSignal) =>
  get<StatusFlag[]>(`/api/admin/status-flags?status=${status}`, signal)
export const actOnStatusFlag = (id: number, action: 'confirm' | 'dismiss') =>
  post<{ id: number; status: string; override: string | null }>(`/api/admin/status-flags/${id}/${action}`, {})

export const fetchMeta = (signal?: AbortSignal) => get<{ season: string; data_as_of: string; run_id: number }>('/api/meta', signal)

// ---------------------------------------------------------------- news agent (D68)

export interface NewsAdjustment {
  id: number; player_id: string; name: string; team: string | null
  kind: 'injury' | 'return' | 'minutes_limit' | 'trade' | 'signing' | 'waived' | 'suspension' | 'season_over' | 'retired' | 'role'
  status: string | null; expected_return: string | null; minutes_cap: number | null; new_team: string | null
  confidence: 'high' | 'medium' | 'low'; summary: string; headline: string; url: string | null; source: string
  published_at: string | null; state: 'active' | 'pending' | 'reverted' | 'expired' | 'superseded' | 'noted'; expires_at: string | null
}
export interface NewsAgentState {
  adjustments: NewsAdjustment[]; items_read: number
  last_run: { at: string; status: string; items: number; message: string | null } | null
}
export const fetchNewsAdjustments = (state: 'open' | 'all' = 'open', signal?: AbortSignal) =>
  get<NewsAgentState>(`/api/admin/news-adjustments?state=${state}`, signal)
export const actOnNewsAdjustment = (id: number, action: 'confirm' | 'revert') =>
  post<{ id: number; state: string }>(`/api/admin/news-adjustments/${id}/${action}`, {})
export const runNewsAgent = () => post<Record<string, number>>('/api/admin/news-agent/run', {})

// ---------------------------------------------------------------- admin (D64)

export const adminSession = (signal?: AbortSignal) => get<{ admin: boolean }>('/api/admin/session', signal)
export const adminLogin = (token: string) => post<{ admin: boolean }>('/api/admin/login', { token })
export const adminLogout = () => post<{ admin: boolean }>('/api/admin/logout', {})
/** season = out for the season · retired = no value now or in dynasty · null = clear the override */
export const setAvailabilityOverride = (playerId: string, status: 'season' | 'retired' | 'out' | null) =>
  post<{ player_id: number; manual_override: string | null }>(`/api/admin/players/${playerId}/availability-override`, { status })
