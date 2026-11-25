// Types and display helpers for player values. Values themselves are computed only by the backend engine
// (backend/fh/engine/valuation.py) — never here (brief: one valuation engine).
import type { Player } from './players'
import type { Cat } from './league'

export type Format = 'dynasty' | 'redraft'
export type Mode = 'per_game' | 'total'
export { CAT_LABEL, type Cat } from './league'

// Mirrors [valuation.sources] in backend/config/engine.toml.
export type ValueSource = 'model' | 'pergame' | 'durable'
export const VALUE_SOURCES: { id: ValueSource; label: string; sub: string }[] = [
  { id: 'model', label: 'Balanced', sub: 'Production, with half the discount for missed games' },
  { id: 'pergame', label: 'Per-Game', sub: 'Production only. Only known injuries cost games' },
  { id: 'durable', label: 'Durability', sub: 'Full discount for missed-games history' },
]

export interface Ranked {
  player: Player
  value: number // 1–100 scale
  rank: number
  posRank: string
  tier: number
  trend: number[] // weekly value history, oldest first, ending now
  change: number // change vs ~30 days ago
  catZ: Record<Cat, number>
  fpts: number
  valuePerGame: number
  valueTotal: number
  vorpPerGame: number
  vorpTotal: number
  expectedGames: number // projected games played (includes the missed-games history)
  gamesLeft?: number // schedule: team games left minus games already known to be missed
  season: import('./api').StatLine | null // this season's real per-game averages (and their z-scores)
}

/** A player's projected per-game number for a category, formatted for a stat cell. */
export function catDisplay(p: Player, c: Cat): string {
  if (c === 'fgp' || c === 'ftp') return (p[c] * 100).toFixed(1)
  if (c === 'ato') return (p.ast / Math.max(p.tov, 0.5)).toFixed(2)
  if (c === 'fgm') return (p.fgp * p.fga).toFixed(1)
  if (c === 'ftm') return (p.ftp * p.fta).toFixed(1)
  return p[c].toFixed(1)
}
