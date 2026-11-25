import { useMemo, useState } from 'react'
import type { Ranked } from '../lib/values'
import { Avatar, Card, InjuryTag, PosChips } from './ui'
import PlayerCard from './PlayerCard'

/** Players-only trade check (no teams): each side is judged at face value, the ranking value you see under your
 * current settings. Uneven trades fill each empty roster spot on the short side with a waiver-level player. */
export default function FaceValueTrade({ all: raw, owner, hasLeague, perGame }: { all: Ranked[]; owner: Map<string, number>; hasLeague: boolean; perGame: boolean }) {
  // With per-game rankings, each value is blended halfway toward the share of the rest of the season the player is
  // expected to play (D66). Rest-of-season rankings already include it.
  const all = useMemo(() => !perGame ? raw : raw.map((r) => {
    const teamLeft = (r.gamesLeft ?? 0) + (r.player.gamesOut ?? 0)
    const share = teamLeft > 0 ? Math.min(1, r.expectedGames / teamLeft) : 0
    return { ...r, value: r.value * (0.5 + 0.5 * share) }
  }).sort((x, y) => y.value - x.value), [raw, perGame])
  const byId = useMemo(() => new Map(all.map((r) => [r.player.id, r])), [all])
  const [a, setA] = useState<string[]>([])
  const [b, setB] = useState<string[]>([])
  const [card, setCard] = useState<string | null>(null)

  // Waiver pickups, best first: your league's healthy free agents (if one is connected), else the players just outside a
  // 12-team × 13-player pool. Each extra empty spot takes the next one down: the second add is worse than the first.
  const waivers = useMemo(() => {
    const pool = hasLeague && owner.size
      ? all.filter((r) => !owner.has(r.player.id) && r.player.injuryStatus !== 'out')
      : all.slice(156)
    return pool.slice(0, 6)
  }, [all, owner, hasLeague])
  const waiverAt = (k: number) => waivers[Math.min(k, waivers.length - 1)]?.value ?? 0
  const waiver = { value: waiverAt(0) }

  const toggle = (side: 'a' | 'b', id: string) => {
    const [cur, set, other, setOther] = side === 'a' ? [a, setA, b, setB] as const : [b, setB, a, setA] as const
    if (cur.includes(id)) return set(cur.filter((x) => x !== id))
    set([...cur, id])
    if (other.includes(id)) setOther(other.filter((x) => x !== id))
  }

  const val = (ids: string[]) => ids.reduce((s, id) => s + (byId.get(id)?.value ?? 0), 0)
  const n = Math.max(a.length, b.length)
  // What each side receives: the other side's players, plus waiver pickups for any empty spots (best first).
  const fillA = n - b.length // side A receives b's players
  const fillB = n - a.length
  const fills = (k: number) => Array.from({ length: k }, (_, i) => waiverAt(i)).reduce((s, v) => s + v, 0)
  const totA = val(b) + fills(fillA)
  const totB = val(a) + fills(fillB)
  const ready = a.length > 0 && b.length > 0
  const big = Math.max(totA, totB) || 1
  const diffPct = ((totA - totB) / big) * 100
  const verdict = !ready ? null : Math.abs(diffPct) < 5 ? 'Fair trade' : diffPct > 0 ? 'Side A wins' : 'Side B wins'

  // Market check (tiers set the price): within a tier players are near-interchangeable, so about even value works;
  // moving up tiers costs 8% per tier (max 40%). Value above waiver level; extra players count 60% / 35% / 20%.
  const market = useMemo(() => {
    if (!ready) return null
    const w = [1, 0.6, 0.35, 0.2]
    const pkg = (ids: string[]) => ids.map((id) => Math.max(0, (byId.get(id)?.value ?? 0) - waiver.value)).sort((x, y) => y - x)
      .reduce((s, v, i) => s + v * (w[i] ?? 0.2), 0)
    const best = [...a, ...b].sort((x, y) => (byId.get(y)?.value ?? 0) - (byId.get(x)?.value ?? 0))[0]
    const starSide = a.includes(best) ? 'B' : 'A' // the side that receives the best player
    const back = starSide === 'A' ? a : b
    const tStar = byId.get(best)?.tier ?? 99
    const tBack = Math.min(...back.map((id) => byId.get(id)?.tier ?? 99))
    const gap = Math.max(0, tBack - tStar)
    const gives = pkg(back)
    const gets = pkg(starSide === 'A' ? b : a)
    const need = gets * (1 + Math.min(0.4, 0.08 * gap))
    const low = need * (gap === 0 ? 0.85 : 0.95)
    const ok = gets <= 0 || (gives >= low && gives <= need * 1.3)
    return { star: byId.get(best)?.player.name ?? '', starSide, gives, gets, need, tStar, tBack, gap, ok, short: gives < low }
  }, [ready, a, b, byId, waiver.value])

  const cardR = card ? byId.get(card) : undefined
  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="order-2 lg:order-1"><Picker title="Side A sends" all={all} picked={a} other={b} onToggle={(id) => toggle('a', id)} onClear={() => setA([])} /></div>
        <Card className="order-1 p-4 lg:order-2">
          {/* Same board header and bar as "With teams": the bar grows from the middle toward the side that comes out ahead. */}
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="truncate font-display text-lg font-bold uppercase">Side A</span>
            <span className={`shrink-0 text-center text-xs font-bold ${!verdict ? 'text-faint' : verdict === 'Fair trade' ? 'text-up' : 'text-gold'}`} aria-live="polite">
              {!ready ? (a.length || b.length ? `Add a player to side ${a.length ? 'B' : 'A'}` : 'Add players') : verdict}
            </span>
            <span className="truncate text-right font-display text-lg font-bold uppercase">Side B</span>
          </div>
          <div className="relative h-3 overflow-hidden rounded-full bg-white/5" role="img"
            aria-label={ready ? `Side A gets ${totA.toFixed(1)}, Side B gets ${totB.toFixed(1)}` : 'Not evaluated yet'}>
            <div className="absolute inset-y-0 left-1/2 z-10 w-px bg-line" />
            {ready && (
              <div className={`absolute inset-y-0 rounded-full ${verdict === 'Fair trade' ? 'bg-up/80' : 'bg-gold/80'}`}
                style={{ ...(diffPct >= 0 ? { right: '50%' } : { left: '50%' }), width: `${Math.min(50, (Math.abs(diffPct) / 25) * 50)}%`, minWidth: 6 }} />
            )}
          </div>
          {ready && (
            <div className="num mt-1 flex justify-between text-[11px]">
              <span className={totA >= totB ? 'text-up' : 'text-down'}>gets {totA.toFixed(1)} ({totA >= totB ? '+' : '−'}{Math.abs(totA - totB).toFixed(1)})</span>
              <span className="text-faint">{Math.abs(diffPct).toFixed(1)}% apart</span>
              <span className={totB >= totA ? 'text-up' : 'text-down'}>gets {totB.toFixed(1)} ({totB >= totA ? '+' : '−'}{Math.abs(totB - totA).toFixed(1)})</span>
            </div>
          )}
          <div className="mt-4 grid grid-cols-2 gap-3">
            <Receives title="Side A receives" ids={b} fill={fillA} byId={byId} waivers={waivers} total={totA} onOpen={setCard} onRemove={(id) => toggle('b', id)} />
            <Receives title="Side B receives" ids={a} fill={fillB} byId={byId} waivers={waivers} total={totB} onOpen={setCard} onRemove={(id) => toggle('a', id)} />
          </div>
          {market && (
            <div className={`mt-4 rounded-xl p-3 text-xs ${market.ok ? 'bg-up/10' : 'bg-gold/10'}`}>
              <b className={market.ok ? 'text-up' : 'text-gold'}>{market.ok ? 'Market check: realistic.' : 'Market check: unlikely to be accepted.'}</b>{' '}
              <span className="text-ink/85">
                {market.gap ? `${market.star} (tier ${market.tStar}) for a tier-${market.tBack} return` : `Same tier: ${market.star} and the return (tier ${market.tStar})`}
                {': '}{market.gives.toFixed(1)} back for {market.gets.toFixed(1)}
                {market.ok ? ', within the usual range.' : market.short
                  ? `; about ${market.need.toFixed(1)} is typical${market.gap ? ` when moving up ${market.gap} tier${market.gap > 1 ? 's' : ''}` : ''}.`
                  : `, far above the usual price (${market.need.toFixed(1)}).`}
              </span>
            </div>
          )}
          <p className="mt-3 text-[11px] text-faint">
            Ranking values under your current settings{perGame ? ', blended with the share of the rest of the season each player is expected to play' : ''}. Empty spots in uneven trades are filled from waivers, best free agent first.
            Market value counts production above waiver level; extra players count less. For roster and weekly-odds impact, use "With teams".
          </p>
          {(a.length > 0 || b.length > 0) && (
            <div className="mt-2 text-right"><button onClick={() => { setA([]); setB([]) }} className="text-xs font-semibold text-faint hover:text-ink">Reset</button></div>
          )}
        </Card>
        <div className="order-3"><Picker title="Side B sends" all={all} picked={b} other={a} onToggle={(id) => toggle('b', id)} onClear={() => setB([])} /></div>
      </div>
      {cardR && <PlayerCard r={cardR} onClose={() => setCard(null)} />}
    </div>
  )
}

function Receives({ title, ids, fill, byId, waivers, total, onOpen, onRemove }: {
  title: string; ids: string[]; fill: number; byId: Map<string, Ranked>; waivers: Ranked[]; total: number
  onOpen: (id: string) => void; onRemove: (id: string) => void
}) {
  return (
    <div>
      <div className="mb-1.5 text-[11px] font-bold uppercase tracking-widest text-faint">{title}</div>
      <div className="space-y-1.5">
        {ids.map((id) => {
          const r = byId.get(id)
          return (
            <div key={id} className="flex items-center gap-1 rounded-xl border border-line/70 bg-white/[0.02] pr-1">
              <button onClick={() => onOpen(id)} className="flex min-w-0 flex-1 items-center gap-2 p-2 text-left" title="Show player card">
                {r && <Avatar player={r.player} size={30} />}
                <span className="min-w-0 flex-1 truncate text-sm font-semibold">{r?.player.name ?? id}</span>
                <span className="num font-display text-base font-bold">{r?.value.toFixed(1)}</span>
              </button>
              <button onClick={() => onRemove(id)} aria-label={`Remove ${r?.player.name ?? id}`} className="rounded px-1.5 text-faint hover:text-ink">✕</button>
            </div>
          )
        })}
        {Array.from({ length: fill }, (_, k) => {
          const w = waivers[Math.min(k, waivers.length - 1)]
          return (
            <div key={`w${k}`} className="flex items-center justify-between gap-2 rounded-xl border border-dashed border-line/70 px-3 py-2 text-sm text-muted"
              title="An empty roster spot, filled from waivers: each extra add is the next-best free agent">
              <span className="min-w-0 truncate">Add #{k + 1}: {w?.player.name ?? 'waiver pickup'}</span>
              <span className="num font-display text-base font-bold text-ink/80">{(w?.value ?? 0).toFixed(1)}</span>
            </div>
          )
        })}
        {ids.length === 0 && <div className="rounded-xl border border-dashed border-line/70 p-3 text-center text-xs text-faint">Pick from the list</div>}
      </div>
      {ids.length > 0 && <div className="num mt-2 border-t border-line/60 pt-1.5 text-right text-sm text-muted">Total <b className="text-ink">{total.toFixed(1)}</b></div>}
    </div>
  )
}

function Picker({ title, all, picked, other, onToggle, onClear }: {
  title: string; all: Ranked[]; picked: string[]; other: string[]; onToggle: (id: string) => void; onClear: () => void
}) {
  const [q, setQ] = useState('')
  const rows = useMemo(() => {
    const query = q.trim().toLowerCase()
    return (query ? all.filter((r) => r.player.name.toLowerCase().includes(query)) : all).slice(0, 80)
  }, [q, all])
  return (
    <Card className="flex max-h-[640px] flex-col p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="px-1 text-sm font-bold">{title}</span>
        {picked.length > 0 && <button onClick={onClear} className="rounded-lg bg-white/5 px-2 py-1 text-xs font-semibold hover:bg-white/10">Clear</button>}
      </div>
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search any player"
        className="mb-2 rounded-xl border border-line bg-panel px-3 py-1.5 text-sm placeholder:text-faint focus:border-accent focus:outline-none" />
      <div className="scrollbar-none -mx-1 flex-1 divide-y divide-line/50 overflow-y-auto px-1">
        {rows.map((r) => {
          const id = r.player.id
          const on = picked.includes(id)
          const elsewhere = other.includes(id)
          return (
            <button key={id} onClick={() => { onToggle(id); setQ('') }} aria-pressed={on}
              className={`flex w-full items-center gap-2.5 rounded-lg px-1.5 py-1.5 text-left transition ${on ? 'bg-accent-soft' : 'hover:bg-white/[0.04]'} ${elsewhere ? 'opacity-45' : ''}`}>
              <Avatar player={r.player} size={28} />
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className={`truncate text-sm font-semibold ${on ? 'text-accent' : ''}`}>{r.player.name}</span>
                  <InjuryTag player={r.player} />
                </span>
                <span className="flex items-center gap-1.5 text-[11px] text-muted"><PosChips r={r} /> {r.player.team}</span>
              </span>
              <span className="num w-10 text-right font-display text-base font-bold">{r.value.toFixed(1)}</span>
              <span className={`grid size-5 shrink-0 place-items-center rounded-full border text-[10px] ${on ? 'border-accent bg-accent text-black' : 'border-line'}`}>{on ? '✓' : ''}</span>
            </button>
          )
        })}
        {rows.length === 0 && <p className="py-6 text-center text-sm text-faint">No players match.</p>}
      </div>
    </Card>
  )
}
