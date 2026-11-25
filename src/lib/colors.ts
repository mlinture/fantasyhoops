// One color grammar for the whole app:
// - every position always has the same color (chips, dots)
// - stat cells are shaded on one green → amber → red scale by how good they are
// - orange (--color-accent) is the only accent; it marks selection and actions, never data
import type { Pos } from './players'

// Static class strings so Tailwind can see them. Colors live in index.css (@theme --color-pg … --color-c).
export const POS_CLASS: Record<Pos, string> = {
  PG: 'bg-pg/15 text-pg ring-pg/30',
  SG: 'bg-sg/15 text-sg ring-sg/30',
  SF: 'bg-sf/15 text-sf ring-sf/30',
  PF: 'bg-pf/15 text-pf ring-pf/30',
  C: 'bg-c/15 text-c ring-c/30',
}

export const POS_DOT: Record<Pos, string> = { PG: 'bg-pg', SG: 'bg-sg', SF: 'bg-sf', PF: 'bg-pf', C: 'bg-c' }

// Five steps, worst → best.
const HEAT = [
  'bg-down/25 text-down',
  'bg-down/10 text-down/85',
  'bg-gold/10 text-gold/90',
  'bg-up/10 text-up/85',
  'bg-up/25 text-up',
] as const

/** 0 = worst, 1 = best. */
export const heatFromPct = (pct: number) => HEAT[Math.min(4, Math.max(0, Math.floor(pct * 5)))]

/** z-score vs. the player pool (already sign-flipped so higher is better). */
export const heatFromZ = (z: number) => (z >= 1 ? HEAT[4] : z >= 0.35 ? HEAT[3] : z > -0.35 ? HEAT[2] : z > -1 ? HEAT[1] : HEAT[0])

/** League rank 1…n, where 1 is best. */
export const heatFromRank = (rank: number, n: number) => heatFromPct(n <= 1 ? 1 : (n - rank) / (n - 1))

export const HEAT_LEGEND = [
  { label: 'Elite', cls: HEAT[4] },
  { label: 'Good', cls: HEAT[3] },
  { label: 'Average', cls: HEAT[2] },
  { label: 'Weak', cls: HEAT[1] },
  { label: 'Poor', cls: HEAT[0] },
]
