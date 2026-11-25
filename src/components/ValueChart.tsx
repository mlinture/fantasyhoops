import { useEffect, useMemo, useRef, useState } from 'react'

/** A player's weekly value history: labelled axes, the current value on the line, and a crosshair + tooltip that
 * snaps to the nearest week (mouse, touch or arrow keys). Every value is also in the table below the chart. */
export default function ValueChart({ values, dates, height = 210 }: { values: number[]; dates: string[]; height?: number }) {
  const wrap = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(520)
  const [hover, setHover] = useState<number | null>(null)
  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(240, Math.round(e.contentRect.width))))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const n = values.length
  const m = { top: 16, right: 44, bottom: 28, left: 34 }
  const w = width - m.left - m.right
  const h = height - m.top - m.bottom
  const { lo, hi, ticks } = useMemo(() => niceScale(values), [values])
  const x = (i: number) => m.left + (n > 1 ? (i * w) / (n - 1) : w / 2)
  const y = (v: number) => m.top + h * (1 - (v - lo) / (hi - lo || 1))
  const up = values[n - 1] >= values[0]
  const color = up ? 'var(--color-up)' : 'var(--color-down)'
  const line = values.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const area = `${line} L${x(n - 1)},${m.top + h} L${x(0)},${m.top + h} Z`
  const label = (d: string) => new Date(`${d}T12:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(w / 64))))  // thin the date labels on narrow screens

  const pick = (clientX: number) => {
    const r = wrap.current?.getBoundingClientRect()
    if (!r || n === 0) return
    const px = clientX - r.left
    const i = n > 1 ? Math.round(((px - m.left) / w) * (n - 1)) : 0
    setHover(Math.min(n - 1, Math.max(0, i)))
  }
  const i = hover
  // Beside the crosshair (right of it, or left near the right edge) so it never covers the point being read.
  const tipLeft = i == null ? 0 : x(i) + 12 + 150 <= width ? x(i) + 12 : Math.max(0, x(i) - 12 - 150)

  if (n === 0) return <p className="text-sm text-faint">No value history yet.</p>
  return (
    <div>
      <div
        ref={wrap}
        className="relative touch-pan-y outline-none"
        tabIndex={0}
        role="img"
        aria-label={`Value ${values[0].toFixed(1)} on ${label(dates[0])} to ${values[n - 1].toFixed(1)} now. Use arrow keys to step through the weeks.`}
        onPointerMove={(e) => pick(e.clientX)}
        onPointerDown={(e) => pick(e.clientX)}
        onPointerLeave={() => setHover(null)}
        onBlur={() => setHover(null)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft') setHover((v) => Math.max(0, (v ?? n) - 1))
          if (e.key === 'ArrowRight') setHover((v) => Math.min(n - 1, (v ?? -1) + 1))
          if (e.key === 'Escape') setHover(null)
        }}
      >
        <svg width={width} height={height} className="block select-none">
          <defs>
            <linearGradient id="vc-fill" x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity="0.22" />
              <stop offset="100%" stopColor={color} stopOpacity="0" />
            </linearGradient>
          </defs>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={m.left} x2={m.left + w} y1={y(t)} y2={y(t)} stroke="currentColor" className="text-white/[0.07]" />
              <text x={m.left - 8} y={y(t)} dy="0.32em" textAnchor="end" className="num fill-[var(--color-faint)] text-[11px]">{t}</text>
            </g>
          ))}
          {dates.map((d, k) => (k % every === 0 || k === n - 1) && (
            <text key={d} x={x(k)} y={height - 8} textAnchor={k === 0 && n > 1 ? 'start' : k === n - 1 && n > 1 ? 'end' : 'middle'}
              className="fill-[var(--color-faint)] text-[11px]">{k === n - 1 ? 'Now' : label(d)}</text>
          ))}
          <path d={area} fill="url(#vc-fill)" />
          <path d={line} fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" />
          {values.map((v, k) => (
            <circle key={k} cx={x(k)} cy={y(v)} r={k === i ? 5.5 : 4} fill={color}
              stroke="var(--color-bg)" strokeWidth={2} />
          ))}
          {/* Direct label: the current value */}
          <text x={x(n - 1) + 9} y={y(values[n - 1])} dy="0.32em" className="num fill-[var(--color-ink)] text-[12px] font-bold">
            {values[n - 1].toFixed(1)}
          </text>
          {i != null && (
            <line x1={x(i)} x2={x(i)} y1={m.top} y2={m.top + h} stroke="currentColor" className="text-white/30" strokeDasharray="3 3" />
          )}
        </svg>
        {i != null && (
          <div className="pointer-events-none absolute top-0 z-10 w-[150px] rounded-lg border border-line bg-panel px-3 py-2 text-xs shadow-lg"
            style={{ left: tipLeft }}>
            <div className="num font-display text-xl font-bold leading-none text-ink">{values[i].toFixed(1)}</div>
            <div className="mt-0.5 text-faint">{i === n - 1 ? 'Now' : `Week of ${label(dates[i])}`}</div>
            {i > 0 && <Delta label="vs prior week" d={values[i] - values[i - 1]} />}
            {i > 0 && i !== 1 && <Delta label={`since ${label(dates[0])}`} d={values[i] - values[0]} />}
          </div>
        )}
      </div>
      <details className="mt-2 text-xs text-muted">
        <summary className="cursor-pointer select-none text-faint hover:text-ink">Show the numbers</summary>
        <table className="num mt-2 w-full max-w-sm">
          <thead><tr className="text-left text-faint"><th className="py-1 font-semibold">Week</th><th className="font-semibold">Value</th><th className="font-semibold">Change</th></tr></thead>
          <tbody>
            {values.map((v, k) => (
              <tr key={k} className="border-t border-line/50">
                <td className="py-1">{k === n - 1 ? 'Now' : label(dates[k])}</td>
                <td className="text-ink">{v.toFixed(1)}</td>
                <td className={k === 0 ? 'text-faint' : v - values[k - 1] >= 0 ? 'text-up' : 'text-down'}>
                  {k === 0 ? '—' : `${v - values[k - 1] >= 0 ? '+' : '−'}${Math.abs(v - values[k - 1]).toFixed(1)}`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  )
}

function Delta({ label, d }: { label: string; d: number }) {
  return (
    <div className="mt-0.5 flex justify-between gap-2">
      <span className="text-faint">{label}</span>
      <span className={`num font-semibold ${d >= 0 ? 'text-up' : 'text-down'}`}>{d >= 0 ? '+' : '−'}{Math.abs(d).toFixed(1)}</span>
    </div>
  )
}

/** Round axis bounds and 3–5 gridline values that bracket the data with a little headroom. */
function niceScale(values: number[]): { lo: number; hi: number; ticks: number[] } {
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = Math.max(max - min, 4)
  const raw = span / 4
  const mag = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((s) => s * mag).find((s) => s >= raw) ?? raw
  const lo = Math.floor((min - span * 0.08) / step) * step
  const hi = Math.ceil((max + span * 0.08) / step) * step
  const ticks: number[] = []
  for (let t = lo; t <= hi + 1e-9; t += step) ticks.push(Math.round(t * 10) / 10)
  return { lo, hi, ticks }
}
