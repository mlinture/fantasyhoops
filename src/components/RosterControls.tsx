import { useEffect, useState } from 'react'
import { CAT_LABEL, LOWER_IS_BETTER, type Cat } from '../lib/league'
import type { Ranked } from '../lib/values'

// Sorting and grouping for roster lists (D69).

export type RosterSort = 'value' | 'fpts' | 'best'
export type RosterGroup = 'none' | 'tier' | 'position' | 'team' | 'status'
export interface RosterView { sort: RosterSort; group: RosterGroup }

export interface RosterItem { player_id: string; r?: Ranked }

const POSITIONS = ['PG', 'SG', 'SF', 'PF', 'C'] as const
const STORAGE = 'fh.rosterView'

/** z-score with "higher is better" for every category (turnovers flipped). */
export function catScore(r: Ranked | undefined, c: Cat): number {
  const z = r?.catZ?.[c] ?? 0
  return LOWER_IS_BETTER.includes(c) ? -z : z
}

/** A player's best categories in this league, strongest first. */
export function strongest(r: Ranked | undefined, cats: Cat[], n = 2): Cat[] {
  if (!r) return []
  return [...cats].sort((a, b) => catScore(r, b) - catScore(r, a)).filter((c) => catScore(r, c) > 0.5).slice(0, n)
}

export function useRosterView(points: boolean, cats: Cat[], storage = STORAGE, initial: Partial<RosterView> = {}): [RosterView, (v: Partial<RosterView>) => void] {
  const [view, setView] = useState<RosterView>(() => {
    const base: RosterView = { sort: 'value', group: 'none', ...initial }
    try {
      const saved = JSON.parse(localStorage.getItem(storage) ?? '{}') as Partial<RosterView>
      return { ...base, ...saved, sort: (['value', 'fpts', 'best'] as const).find((x) => x === saved.sort) ?? base.sort }
    } catch {
      return base
    }
  })
  // A choice that doesn't apply to this league falls back to value.
  const fixed: RosterView = { ...view, sort: (view.sort === 'fpts' && !points) || (view.sort === 'best' && (points || !cats.length)) ? 'value' : view.sort }
  useEffect(() => {
    try { localStorage.setItem(storage, JSON.stringify(view)) } catch { /* storage unavailable */ }
  }, [view, storage])
  return [fixed, (v) => setView((cur) => ({ ...cur, ...v }))]
}

/** The number shown on each row for the chosen sort. */
export function metric(item: RosterItem, view: RosterView, cats: Cat[]): { text: string; title: string } {
  const r = item.r
  if (!r) return { text: '—', title: 'Not ranked' }
  switch (view.sort) {
    case 'fpts': return { text: r.fpts.toFixed(1), title: 'Projected fantasy points per game' }
    case 'best': {
      const best = strongest(r, cats, 1)[0]
      return best ? { text: CAT_LABEL[best], title: `Strongest category: ${CAT_LABEL[best]} (${catScore(r, best).toFixed(1)})` } : { text: '—', title: 'No standout category' }
    }
    default: return { text: r.value.toFixed(1), title: 'Value' }
  }
}

function compare(a: RosterItem, b: RosterItem, view: RosterView, cats: Cat[]): number {
  const v = (x: RosterItem) => x.r?.value ?? 0
  if (view.sort === 'fpts') return (b.r?.fpts ?? 0) - (a.r?.fpts ?? 0)
  if (view.sort === 'best') {
    const top = (x: RosterItem) => Math.max(0, ...cats.map((c) => catScore(x.r, c)))
    return top(b) - top(a) || v(b) - v(a)
  }
  return v(b) - v(a)
}

function groupOf(item: RosterItem, group: RosterGroup): string {
  const p = item.r?.player
  if (group === 'tier') return item.r ? `Tier ${item.r.tier}` : 'Unranked'
  if (group === 'position') return p?.pos?.find((x) => (POSITIONS as readonly string[]).includes(x)) ?? 'Other'
  if (group === 'team') return p?.team ?? 'No team'
  if (group === 'status') {
    const s = p?.injuryStatus ?? 'healthy'
    return s === 'healthy' ? 'Healthy' : s === 'out' ? 'Out' : 'Day-to-day / questionable'
  }
  return ''
}

/** Sorted rows, split into groups (one unnamed group when not grouping). */
export function arrange<T extends RosterItem>(items: T[], view: RosterView, cats: Cat[]): { label: string; items: T[] }[] {
  const sorted = [...items].sort((a, b) => compare(a, b, view, cats))
  if (view.group === 'none') return [{ label: '', items: sorted }]
  const groups = new Map<string, T[]>()
  for (const it of sorted) {
    const g = groupOf(it, view.group)
    groups.set(g, [...(groups.get(g) ?? []), it])
  }
  const order = view.group === 'position' ? [...POSITIONS, 'Other']
    : view.group === 'status' ? ['Healthy', 'Day-to-day / questionable', 'Out']
    : view.group === 'tier' ? [...groups.keys()].sort((a, b) => (Number(a.slice(5)) || 999) - (Number(b.slice(5)) || 999))
    : [...groups.keys()].sort()
  return order.filter((g) => groups.has(g)).map((g) => ({ label: g, items: groups.get(g)! }))
}

const selectCls = 'rounded-lg border border-line bg-panel px-2 py-1 text-xs font-semibold text-ink focus:border-accent focus:outline-none'

export function RosterControls({ view, onChange, points, cats, tiers = false }: {
  view: RosterView; onChange: (v: Partial<RosterView>) => void; points: boolean; cats: Cat[]; tiers?: boolean
}) {
  const sorts: { id: RosterSort; label: string }[] = [
    { id: 'value', label: 'Value' },
    ...(points ? [{ id: 'fpts' as const, label: 'Fantasy points' }] : cats.length ? [{ id: 'best' as const, label: 'Strongest category' }] : []),
  ]
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
      <label className="flex items-center gap-1.5">Sort
        <select className={selectCls} value={view.sort} onChange={(e) => onChange({ sort: e.target.value as RosterSort })}>
          {sorts.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5">Group
        <select className={selectCls} value={view.group} onChange={(e) => onChange({ group: e.target.value as RosterGroup })}>
          <option value="none">None</option>
          {tiers && <option value="tier">Tier</option>}
          <option value="position">Position</option>
          <option value="team">NBA team</option>
          <option value="status">Health</option>
        </select>
      </label>
    </div>
  )
}
