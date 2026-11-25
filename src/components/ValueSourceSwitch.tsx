import { useEffect, useRef, useState } from 'react'
import { useSettings } from '../lib/settings'
import { VALUE_SOURCES } from '../lib/values'

/** Global value-source picker in the header. Every value on every page follows it. */
export default function ValueSourceSwitch() {
  const { valueSource, setValueSource, mode } = useSettings()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const current = VALUE_SOURCES.find((s) => s.id === valueSource) ?? VALUE_SOURCES[0]

  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex items-center gap-2 rounded-xl border border-line bg-panel px-3 py-1.5 text-sm transition hover:border-accent"
      >
        <span className="hidden text-[10px] font-bold uppercase tracking-widest text-muted sm:inline">Values</span>
        <span className="font-semibold">{current.label}</span>
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className={`text-muted transition ${open ? 'rotate-180' : ''}`} aria-hidden>
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {open && (
        <div role="listbox" aria-label="Value source" className="absolute right-0 top-full z-40 mt-2 w-72 overflow-hidden rounded-2xl border border-line bg-panel p-1.5 shadow-2xl">
          <div className="px-3 pt-2 pb-1.5 text-[11px] text-faint">
            {mode === 'total'
              ? 'Rest-of-season mode already counts expected games, so this applies when you switch back to Per game.'
              : 'Every value, rank and trade grade in the app uses this.'}
          </div>
          {VALUE_SOURCES.map((s) => {
            const on = s.id === valueSource
            return (
              <button
                key={s.id}
                role="option"
                aria-selected={on}
                onClick={() => {
                  setValueSource(s.id)
                  setOpen(false)
                }}
                className={`flex w-full items-start gap-3 rounded-xl px-3 py-2.5 text-left transition ${on ? 'bg-accent-soft' : 'hover:bg-white/5'}`}
              >
                <span className={`mt-1 grid size-4 shrink-0 place-items-center rounded-full border-2 ${on ? 'border-accent' : 'border-line'}`}>
                  {on && <span className="size-1.5 rounded-full bg-accent" />}
                </span>
                <span>
                  <span className={`block text-sm font-semibold ${on ? 'text-accent' : ''}`}>{s.label}</span>
                  <span className="block text-xs text-muted">{s.sub}</span>
                </span>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}
