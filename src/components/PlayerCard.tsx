import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { CAT_LABEL, catDisplay, type Cat, type Ranked } from '../lib/values'
import { useSettings } from '../lib/settings'
import { heatFromZ } from '../lib/colors'
import { Avatar, Card, InjuryTag, PosChips } from './ui'
import { fmtFp } from '../lib/format'

const CATS: Cat[] = ['pts', 'reb', 'ast', 'stl', 'blk', 'tpm', 'fgp', 'ftp', 'tov']

/** A player's card in a dialog: value, projected stats (shaded vs. the pool), this season, a link to the full page. */
export default function PlayerCard({ r, onClose, note }: { r: Ranked; onClose: () => void; note?: React.ReactNode }) {
  const { league } = useSettings()
  const p = r.player
  const points = league.scoring === 'points'
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const s = r.season
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4 backdrop-blur-sm" onClick={onClose}>
      <Card className="relative w-full max-w-md overflow-hidden p-5" >
        <div role="dialog" aria-modal="true" aria-label={p.name} onClick={(e) => e.stopPropagation()}>
          <div className="pointer-events-none absolute -top-20 -right-20 size-56 rounded-full opacity-25 blur-3xl" style={{ background: p.teamColor ?? '#555' }} />
          <button type="button" onClick={(e) => { e.stopPropagation(); onClose() }} aria-label="Close"
            className="absolute top-2 right-2 z-20 grid size-8 place-items-center rounded-lg text-faint hover:bg-white/10 hover:text-ink">✕</button>
          <div className="relative flex items-center gap-4">
            <Avatar player={p} size={64} />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <h2 className="truncate font-display text-2xl font-bold uppercase leading-tight">{p.name}</h2>
                <InjuryTag player={p} long />
              </div>
              <div className="mt-1 flex items-center gap-2 text-sm text-muted"><PosChips r={r} /> {p.team}{p.age != null && ` · ${p.age}y`}</div>
              <div className="mt-1 text-xs text-faint">#{r.rank} overall · tier {r.tier} · <span title={`About ${r.expectedGames.toFixed(0)} expected after the missed-games history`}>{r.gamesLeft ?? r.expectedGames.toFixed(0)} games left</span></div>
            </div>
            <div className="mr-8 text-right">
              <div className="text-[10px] font-bold uppercase tracking-widest text-muted">Value</div>
              <div className="num font-display text-4xl font-bold leading-none">{r.value.toFixed(0)}</div>
            </div>
          </div>
          {note && <div className="relative mt-3 rounded-lg bg-gold/10 px-3 py-2 text-xs text-gold">{note}</div>}

          <div className="relative mt-4 text-[11px] font-bold uppercase tracking-widest text-faint">Projected per game</div>
          <div className="relative mt-1.5 grid grid-cols-5 gap-1.5">
            {points && (
              <div className="col-span-1 rounded-lg bg-accent-soft px-2 py-1.5">
                <div className="text-[10px] font-bold opacity-80">FP</div>
                <div className="num font-display text-lg font-bold">{fmtFp(r.fpts)}</div>
              </div>
            )}
            {CATS.slice(0, points ? 9 : 10).map((c) => (
              <div key={c} className={`rounded-lg px-2 py-1.5 ${heatFromZ(r.catZ[c])}`}>
                <div className="text-[10px] font-bold opacity-80">{CAT_LABEL[c]}</div>
                <div className="num font-display text-lg font-bold">{catDisplay(p, c)}</div>
              </div>
            ))}
            {!points && (
              <div className="rounded-lg bg-white/[0.03] px-2 py-1.5">
                <div className="text-[10px] font-bold opacity-80">MIN</div>
                <div className="num font-display text-lg font-bold">{p.min}</div>
              </div>
            )}
          </div>

          {s && s.gp > 0 && (
            <div className="relative mt-3 rounded-lg bg-white/[0.03] px-3 py-2 text-xs">
              <div className="mb-0.5 font-bold uppercase tracking-widest text-faint">This season · {s.gp} games</div>
              <div className="num flex flex-wrap gap-x-3 text-ink/85">
                {points && <span><b>{fmtFp(s.fpts)}</b> FP</span>}
                <span>{s.min.toFixed(1)} min</span><span>{s.pts.toFixed(1)} pts</span><span>{s.reb.toFixed(1)} reb</span>
                <span>{s.ast.toFixed(1)} ast</span><span>{s.stl.toFixed(1)} stl</span><span>{s.blk.toFixed(1)} blk</span>
              </div>
            </div>
          )}

          <Link to={`/player/${p.id}`} className="relative mt-4 block rounded-xl bg-white/5 py-2 text-center text-sm font-semibold hover:bg-white/10">
            Full profile →
          </Link>
        </div>
      </Card>
    </div>
  )
}
