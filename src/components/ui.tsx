import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Player, Pos } from '../lib/players'
import type { Ranked } from '../lib/values'
import { headshot, teamLogo } from '../lib/images'
import { HEAT_LEGEND, POS_CLASS } from '../lib/colors'

export function HeatLegend({ className = 'border-t border-line/60 px-4 py-2.5' }: { className?: string }) {
  return (
    <div className={`flex flex-wrap items-center justify-end gap-1.5 text-[10px] font-semibold ${className}`}>
      {HEAT_LEGEND.map((h) => (
        <span key={h.label} className={`rounded px-1.5 py-0.5 ${h.cls}`}>{h.label}</span>
      ))}
    </div>
  )
}

/** Position chip in the position's fixed color, e.g. "PG 3" or just "PG". */
export function PosChip({ pos, rank, className = '' }: { pos: Pos; rank?: number | string; className?: string }) {
  return (
    <span className={`num inline-flex shrink-0 items-center rounded px-1.5 py-px text-[10px] font-bold tracking-wide ring-1 ring-inset ${POS_CLASS[pos]} ${className}`}>
      {pos}
      {rank !== undefined && <span className="ml-1">{rank}</span>}
    </span>
  )
}

/** Chips for a ranked player: primary position with its rank, then any secondary positions. */
export function PosChips({ r }: { r: Ranked }) {
  const [primary, ...rest] = r.player.pos
  return (
    <span className="inline-flex items-center gap-1">
      <PosChip pos={primary} rank={r.posRank.slice(primary.length)} />
      {rest.map((p) => <PosChip key={p} pos={p} />)}
    </span>
  )
}

/** A stat cell shaded on the shared heat scale (see lib/colors). */
export function HeatCell({ label, value, cls, className = '' }: { label?: string; value: React.ReactNode; cls: string; className?: string }) {
  return (
    <span className={`num inline-flex flex-col items-center justify-center rounded-md px-1.5 py-1 leading-none ${cls} ${className}`}>
      {label && <span className="mb-0.5 text-[9px] font-bold opacity-70">{label}</span>}
      <span className="text-xs font-semibold">{value}</span>
    </span>
  )
}

/** Official ESPN headshot on a team-color disc, with a team logo badge; initials if the image is missing. */
export function Avatar({ player, size = 40, logo = size >= 30 }: { player: Player; size?: number; logo?: boolean }) {
  const color = player.teamColor ?? '#555'
  // Failures are remembered per image, so a reused Avatar for another player tries again.
  const [failed, setFailed] = useState<string | null>(null)
  const [logoFailed, setLogoFailed] = useState<string | null>(null)
  const shot = headshot(player.espnId)
  const src = shot && failed !== shot ? shot : null
  const logoUrl = teamLogo(player.team)
  const logoSrc = logoUrl && logoFailed !== logoUrl ? logoUrl : null
  const initials = player.name
    .split(' ')
    .map((w) => w[0])
    .slice(0, 2)
    .join('')
  const badge = Math.max(14, Math.round(size * 0.42))
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <div
        className="grid size-full place-items-center overflow-hidden rounded-full font-display font-bold text-white"
        style={{
          fontSize: size * 0.38,
          background: `radial-gradient(circle at 30% 25%, ${color}, ${color}88 60%, #0a0d14)`,
          boxShadow: `inset 0 0 0 2px ${color}66`,
        }}
      >
        {src ? (
          // ESPN headshots are 4:3 with the face in the upper middle: crop to the face.
          <img src={src} alt="" loading="lazy" onError={() => setFailed(shot)}
            className="h-full w-full scale-[1.35] object-cover object-top" style={{ transformOrigin: '50% 12%' }} />
        ) : initials}
      </div>
      {logo && logoSrc && (
        <img src={logoSrc} alt={player.team} title={player.team} loading="lazy" onError={() => setLogoFailed(logoUrl)}
          className="absolute -right-1 -bottom-1 rounded-full bg-bg p-[1px] ring-1 ring-line"
          style={{ width: badge, height: badge }} />
      )}
    </div>
  )
}

export function Sparkline({ data: raw, width = 72, height = 24, strokeWidth = 1.75 }: { data: number[]; width?: number; height?: number; strokeWidth?: number }) {
  // One point (no history yet) draws as a flat line.
  const data = raw.length > 1 ? raw : [raw[0] ?? 0, raw[0] ?? 0]
  const lo = Math.min(...data)
  const hi = Math.max(...data)
  const pad = strokeWidth
  const xs = data.map((_, i) => pad + (i * (width - pad * 2)) / (data.length - 1))
  const ys = data.map((v) => pad + (height - pad * 2) * (1 - (v - lo) / (hi - lo || 1)))
  const d = xs.map((x, i) => `${i ? 'L' : 'M'}${x.toFixed(1)},${ys[i].toFixed(1)}`).join(' ')
  const up = data[data.length - 1] >= data[0]
  const color = up ? 'var(--color-up)' : 'var(--color-down)'
  const id = `g${Math.round(lo * 1000)}${Math.round(hi * 1000)}${data.length}${width}`
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden>
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.25" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${d} L${xs[xs.length - 1]},${height} L${xs[0]},${height} Z`} fill={`url(#${id})`} />
      <path d={d} fill="none" stroke={color} strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

export function Change({ value, className = '' }: { value: number; className?: string }) {
  if (Math.abs(value) < 0.1) return <span className={`num text-faint ${className}`}>—</span>
  const up = value > 0
  return (
    <span className={`num font-semibold ${up ? 'text-up' : 'text-down'} ${className}`}>
      {up ? '▲' : '▼'} {Math.abs(value).toFixed(1)}
    </span>
  )
}

export function ValueBadge({ value, size = 'md' }: { value: number; size?: 'md' | 'lg' }) {
  const big = size === 'lg'
  return (
    <div className={`num font-display font-bold leading-none ${big ? 'text-5xl' : 'text-2xl'}`}>
      {value.toFixed(1)}
    </div>
  )
}

/** "Nov 27" from "2026-11-27" (local noon, so the date never shifts across time zones). */
function shortReturn(iso: string): string {
  return new Date(`${iso}T12:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function InjuryTag({ player, long = false }: { player: Player; long?: boolean }) {
  if (!player.injury) return null
  const out = player.injury === 'OUT'
  const ret = player.expectedReturn
  // Far-off returns (next season) read better as "season"; ESPN uses a July date for season-ending injuries.
  const seasonOver = ret ? new Date(`${ret}T12:00`).getMonth() >= 5 && new Date(`${ret}T12:00`).getMonth() <= 8 : false
  const when = ret ? (seasonOver ? 'season' : shortReturn(ret)) : null
  const title = ret
    ? `${player.injuryStatus === 'out' ? 'Out' : 'Day-to-day'} · projected return ${seasonOver ? 'next season' : `on ${shortReturn(ret)}`}${player.gamesOut ? ` (${player.gamesOut} games)` : ''}`
    : undefined
  return (
    <span title={title} className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-bold tracking-wide ${out ? 'bg-down/15 text-down' : 'bg-gold/15 text-gold'}`}>
      {player.injury}
      {when && out && <span className="font-semibold opacity-80"> · {long ? (seasonOver ? 'out for season' : `back ${when}`) : seasonOver ? 'season' : when}</span>}
    </span>
  )
}

export function Segmented<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: { value: T; label: string; disabled?: boolean; title?: string }[] }) {
  return (
    <div className="inline-flex rounded-xl border border-line bg-panel p-1">
      {options.map((o) => (
        <button
          key={o.value}
          onClick={() => onChange(o.value)}
          disabled={o.disabled}
          title={o.title}
          className={`rounded-lg px-3.5 py-1.5 text-sm font-semibold transition ${
            value === o.value ? 'bg-accent text-black shadow-[0_0_20px_-4px_var(--color-accent)]'
              : o.disabled ? 'cursor-not-allowed text-faint opacity-50' : 'text-muted hover:text-ink'
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

export function PlayerLine({ r, right }: { r: Ranked; right?: React.ReactNode }) {
  const p = r.player
  return (
    <Link to={`/player/${p.id}`} className="flex min-w-0 items-center gap-3">
      <Avatar player={p} size={38} />
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="truncate font-semibold">{p.name}</span>
          <InjuryTag player={p} />
        </div>
        <div className="flex items-center gap-1.5 text-xs text-muted">
          <PosChips r={r} /> {p.team}{p.age != null && ` · ${p.age}y`} {right}
        </div>
      </div>
    </Link>
  )
}

export function Card({ children, className = '' }: { children: React.ReactNode; className?: string }) {
  return <div className={`rounded-2xl border border-line bg-card/80 backdrop-blur ${className}`}>{children}</div>
}

export function SectionTitle({ children, sub }: { children: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="mb-4">
      <h1 className="font-display text-3xl font-bold uppercase tracking-wide sm:text-4xl">{children}</h1>
      {sub && <p className="mt-1 text-sm text-muted">{sub}</p>}
    </div>
  )
}
