// Turn a platform's league-settings payload into a LeagueConfig.
// Network calls are NOT made here: ESPN and Yahoo both need a server in the middle
// (ESPN blocks browser cross-origin reads and private leagues need the espn_s2 + SWID cookies;
// Yahoo OAuth needs the client secret kept server-side). The server fetches, these functions map.
//
// TODO(verify): the ESPN stat-id table below is from community docs, not an official spec.
// Check it against a real `?view=mSettings` response before relying on it.

import { DEFAULT_LEAGUE, orderCats, type Cat, type LeagueConfig, type PtsStat, type Weights } from './league'

export type DetectedFormat = 'h2h-cats' | 'h2h-most-cats' | 'roto' | 'h2h-points' | 'season-points'

export interface SyncResult {
  league: LeagueConfig
  format: DetectedFormat
  /** Categories or point stats the league uses that the app can't score yet. */
  unsupported: string[]
}

const zeroWeights = (): Weights => ({ pts: 0, reb: 0, ast: 0, stl: 0, blk: 0, tpm: 0, tov: 0, fgm: 0, fga: 0, ftm: 0, fta: 0 })

// ---------------- ESPN (fantasy.espn.com, game code "fba") ----------------
// GET https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leagues/{id}?view=mSettings
// ESPN names a season by the year it ends (2026-27 season = 2027).

const ESPN_STAT: Record<number, string> = {
  0: 'PTS', 1: 'BLK', 2: 'STL', 3: 'AST', 4: 'OREB', 5: 'DREB', 6: 'REB', 11: 'TO',
  13: 'FGM', 14: 'FGA', 15: 'FTM', 16: 'FTA', 17: '3PM', 18: '3PA', 19: 'FG%', 20: 'FT%', 21: '3P%',
  37: 'DD', 38: 'TD',
}

interface EspnSettings {
  settings?: {
    name?: string
    scoringSettings?: {
      scoringType?: string // H2H_CATEGORY | H2H_MOST_CATEGORIES | ROTO | H2H_POINTS | TOTAL_SEASON_POINTS
      scoringItems?: { statId: number; points?: number; isReverseItem?: boolean }[]
    }
  }
}

export function fromEspn(json: EspnSettings): SyncResult {
  const s = json.settings?.scoringSettings ?? {}
  const type = s.scoringType ?? ''
  const items = s.scoringItems ?? []
  const format: DetectedFormat =
    type === 'H2H_POINTS' ? 'h2h-points'
    : type === 'TOTAL_SEASON_POINTS' ? 'season-points'
    : type === 'ROTO' ? 'roto'
    : type === 'H2H_MOST_CATEGORIES' ? 'h2h-most-cats'
    : 'h2h-cats'
  const labels = items.map((i) => ESPN_STAT[i.statId] ?? `stat ${i.statId}`)
  return build(json.settings?.name, 'espn', format, labels, items.map((i) => i.points ?? 0))
}

// ---------------- Yahoo (game code "nba") ----------------
// GET .../fantasy/v2/league/{league_key}/settings  (OAuth 2). Yahoo returns display names, so map by name.

interface YahooSettings {
  name?: string
  scoring_type?: string // head | headone | headpoint | roto | point
  stat_categories?: { stats: { stat: { stat_id: number; display_name: string; is_only_display_stat?: string | number } }[] }
  stat_modifiers?: { stats: { stat: { stat_id: number; value: string | number } }[] }
}

export function fromYahoo(json: YahooSettings): SyncResult {
  const t = json.scoring_type ?? ''
  const format: DetectedFormat =
    t === 'headpoint' ? 'h2h-points' : t === 'point' ? 'season-points' : t === 'roto' ? 'roto' : t === 'headone' ? 'h2h-most-cats' : 'h2h-cats'
  const mods = new Map((json.stat_modifiers?.stats ?? []).map(({ stat }) => [stat.stat_id, Number(stat.value)]))
  const scored = (json.stat_categories?.stats ?? []).filter(({ stat }) => !Number(stat.is_only_display_stat ?? 0))
  const labels = scored.map(({ stat }) => yahooName(stat.display_name))
  return build(json.name, 'yahoo', format, labels, scored.map(({ stat }) => mods.get(stat.stat_id) ?? 0))
}

const yahooName = (n: string) => ({ '3PTM': '3PM', ST: 'STL', 'A/T': 'A/TO', FGM: 'FGM', FTM: 'FTM' } as Record<string, string>)[n] ?? n

// ---------------- shared ----------------

const LABEL_TO_CAT: Record<string, Cat> = {
  PTS: 'pts', REB: 'reb', AST: 'ast', STL: 'stl', BLK: 'blk', '3PM': 'tpm', 'FG%': 'fgp', 'FT%': 'ftp', TO: 'tov', 'A/TO': 'ato', FGM: 'fgm', FTM: 'ftm',
}
const LABEL_TO_PTS: Record<string, PtsStat> = {
  PTS: 'pts', REB: 'reb', AST: 'ast', STL: 'stl', BLK: 'blk', '3PM': 'tpm', TO: 'tov', FGM: 'fgm', FGA: 'fga', FTM: 'ftm', FTA: 'fta',
}

function build(name: string | undefined, source: 'espn' | 'yahoo', format: DetectedFormat, labels: string[], points: number[]): SyncResult {
  const isPoints = format === 'h2h-points' || format === 'season-points'
  const unsupported: string[] = []
  if (isPoints) {
    const weights = zeroWeights()
    labels.forEach((l, i) => {
      const k = LABEL_TO_PTS[l]
      if (k) weights[k] = points[i]
      else if (points[i]) unsupported.push(`${l} (${points[i]})`)
    })
    return { format, unsupported, league: { ...DEFAULT_LEAGUE, source, name, scoring: 'points', weights } }
  }
  const cats: Cat[] = []
  for (const l of labels) {
    const c = LABEL_TO_CAT[l]
    if (c) cats.push(c)
    else unsupported.push(l)
  }
  return { format, unsupported, league: { ...DEFAULT_LEAGUE, source, name, scoring: 'cats', cats: cats.length ? orderCats(cats) : DEFAULT_LEAGUE.cats } }
}

/** Pull a league id out of a pasted ESPN league URL, or accept a bare number. */
export function parseEspnLeagueId(input: string): string | null {
  const t = input.trim()
  if (/^\d{3,12}$/.test(t)) return t
  const m = t.match(/[?&]leagueId=(\d{3,12})/i)
  return m ? m[1] : null
}

/** Sleeper takes either a username (imports every league) or a numeric league id (just that one). */
export function parseSleeperInput(input: string): { kind: 'league' | 'user'; value: string } | null {
  const t = input.trim()
  const fromUrl = t.match(/sleeper\.(?:com|app)\/leagues\/(\d{10,20})/i)
  if (fromUrl) return { kind: 'league', value: fromUrl[1] }
  if (/^\d{10,20}$/.test(t)) return { kind: 'league', value: t }
  if (/^[A-Za-z0-9_]{2,20}$/.test(t)) return { kind: 'user', value: t }
  return null
}

/** Pull a Fantrax league id out of a pasted league URL, or accept a bare id. */
export function parseFantraxLeagueId(input: string): string | null {
  const t = input.trim()
  const m = t.match(/fantrax\.com\/fantasy\/league\/([a-z0-9]{8,24})/i) ?? t.match(/[?&]leagueId=([a-z0-9]{8,24})/i)
  if (m) return m[1]
  return /^[a-z0-9]{8,24}$/i.test(t) && /[a-z]/i.test(t) ? t : null
}
