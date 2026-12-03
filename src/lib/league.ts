// League configuration: what the rankings are scored against.
// Filled either by a synced ESPN / Yahoo league (see sync.ts) or by hand on the League page.

export type Scoring = 'cats' | 'points'
export type Source = 'manual' | 'espn' | 'yahoo' | 'sleeper'

// Categories the app can score today from the stats it has.
export const ALL_CATS = ['pts', 'reb', 'ast', 'stl', 'blk', 'tpm', 'fgp', 'ftp', 'tov', 'ato', 'fgm', 'ftm'] as const
export type Cat = (typeof ALL_CATS)[number]
export const CAT_LABEL: Record<Cat, string> = {
  pts: 'PTS', reb: 'REB', ast: 'AST', stl: 'STL', blk: 'BLK', tpm: '3PM',
  fgp: 'FG%', ftp: 'FT%', tov: 'TO', ato: 'A/TO', fgm: 'FGM', ftm: 'FTM',
}
export const LOWER_IS_BETTER: Cat[] = ['tov']

// Common league categories that need stats the sample data doesn't carry yet (shown disabled).
export const PENDING_CATS = ['3P%', 'OREB', 'DREB', 'DD', 'TD'] as const

// Stats that can carry a point value.
// The last six are bonuses: points for a double-double, triple-double, or a 40 / 50-point, 20-rebound, 15-assist game.
export const PTS_STATS = ['pts', 'reb', 'ast', 'stl', 'blk', 'tpm', 'tov', 'fgm', 'fga', 'ftm', 'fta', 'dd', 'td', 'pts40', 'pts50', 'reb20', 'ast15'] as const
export const BONUS_STATS = ['dd', 'td', 'pts40', 'pts50', 'reb20', 'ast15'] as const
export type PtsStat = (typeof PTS_STATS)[number]
export const PTS_LABEL: Record<PtsStat, string> = {
  pts: 'PTS', reb: 'REB', ast: 'AST', stl: 'STL', blk: 'BLK', tpm: '3PM', tov: 'TO',
  fgm: 'FGM', fga: 'FGA', ftm: 'FTM', fta: 'FTA',
  dd: 'DD', td: 'TD', pts40: '40+ PTS', pts50: '50+ PTS', reb20: '20+ REB', ast15: '15+ AST',
}
export type Weights = Record<PtsStat, number>

export const ZERO_WEIGHTS: Weights = { pts: 0, reb: 0, ast: 0, stl: 0, blk: 0, tpm: 0, tov: 0, fgm: 0, fga: 0, ftm: 0, fta: 0, dd: 0, td: 0, pts40: 0, pts50: 0, reb20: 0, ast15: 0 }

export const CAT_PRESETS: { id: string; label: string; cats: Cat[] }[] = [
  { id: '9cat', label: '9-Cat', cats: ['pts', 'reb', 'ast', 'stl', 'blk', 'tpm', 'fgp', 'ftp', 'tov'] },
  { id: '8cat', label: '8-Cat (no TO)', cats: ['pts', 'reb', 'ast', 'stl', 'blk', 'tpm', 'fgp', 'ftp'] },
]

export const POINT_PRESETS: { id: string; label: string; weights: Weights }[] = [
  {
    id: 'espn', label: 'ESPN default',
    weights: { ...ZERO_WEIGHTS, pts: 1, reb: 1, ast: 2, stl: 4, blk: 4, tpm: 1, tov: -2, fgm: 2, fga: -1, ftm: 1, fta: -1 },
  },
  {
    id: 'yahoo', label: 'Yahoo default',
    weights: { ...ZERO_WEIGHTS, pts: 1, reb: 1.2, ast: 1.5, stl: 3, blk: 3, tov: -1 },
  },
]

export interface LeagueConfig {
  source: Source
  name?: string // synced league name
  scoring: Scoring
  cats: Cat[]
  weights: Weights
}

// No league imported yet: ESPN's default points scoring.
export const DEFAULT_LEAGUE: LeagueConfig = {
  source: 'manual',
  scoring: 'points',
  cats: CAT_PRESETS[0].cats,
  weights: POINT_PRESETS[0].weights, // ESPN-first
}

/** Short label for chips and subtitles, e.g. "9-Cat", "11-Cat custom", "ESPN points". */
export function leagueLabel(l: LeagueConfig): string {
  if (l.scoring === 'points') {
    const p = POINT_PRESETS.find((x) => PTS_STATS.every((s) => x.weights[s] === l.weights[s]))
    return p ? `${p.label.replace(' default', '')} points` : 'Custom points'
  }
  const p = CAT_PRESETS.find((x) => x.cats.length === l.cats.length && x.cats.every((c) => l.cats.includes(c)))
  return p ? p.label.replace(' (no TO)', '') : `${l.cats.length}-Cat custom`
}

/** Keep categories in canonical order. */
export const orderCats = (cats: Cat[]) => ALL_CATS.filter((c) => cats.includes(c))

/** Parse whatever came out of storage; fall back to defaults field by field. */
export function sanitizeLeague(raw: unknown): LeagueConfig {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Partial<LeagueConfig>
  const cats = Array.isArray(r.cats) ? orderCats(r.cats.filter((c): c is Cat => (ALL_CATS as readonly string[]).includes(c))) : []
  const weights = { ...DEFAULT_LEAGUE.weights }
  if (r.weights && typeof r.weights === 'object') {
    for (const s of PTS_STATS) if (typeof r.weights[s] === 'number' && isFinite(r.weights[s])) weights[s] = r.weights[s]
  }
  return {
    source: r.source === 'espn' || r.source === 'yahoo' || r.source === 'sleeper' ? r.source : 'manual',
    name: typeof r.name === 'string' ? r.name : undefined,
    scoring: r.scoring === 'points' ? 'points' : 'cats',
    cats: cats.length ? cats : DEFAULT_LEAGUE.cats,
    weights,
  }
}
