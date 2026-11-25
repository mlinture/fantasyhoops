// The selected fantasy league (from /api/leagues/{id}) in the shape My Team and the trade Roster Impact use.
import { useData, useSettings } from './settings'
import type { Cat } from './values'
import { LOWER_IS_BETTER } from './league'
import type { Player } from './players'

export interface League {
  leagueId: number
  teamIds: number[]
  teamNames: string[]
  myTeam: number // index into teamIds / teamNames / rosters
  rosters: string[][] // active player ids per team (IR excluded)
}

export function useLeague(): League | null {
  const { leagueDetail } = useData()
  const { leagueId, myTeamId } = useSettings()
  if (!leagueDetail || leagueDetail.league_id !== leagueId) return null
  const teams = leagueDetail.teams
  const mine = Math.max(0, teams.findIndex((t) => t.team_id === myTeamId))
  return {
    leagueId: leagueDetail.league_id,
    teamIds: teams.map((t) => t.team_id),
    teamNames: teams.map((t) => t.name),
    myTeam: mine,
    rosters: teams.map((t) => t.roster.filter((e) => e.slot !== 'IR').map((e) => e.player_id)),
  }
}

/** Per-game team totals from players' projected lines (percentages volume-weighted). */
export function teamCats(players: Player[]): Record<Cat, number> {
  const sum = (k: keyof Player) => players.reduce((s, p) => s + (p[k] as number), 0)
  const fga = sum('fga')
  const fta = sum('fta')
  const fgm = players.reduce((s, p) => s + p.fgp * p.fga, 0)
  const ftm = players.reduce((s, p) => s + p.ftp * p.fta, 0)
  return {
    pts: sum('pts'), reb: sum('reb'), ast: sum('ast'), stl: sum('stl'), blk: sum('blk'), tpm: sum('tpm'),
    fgp: fga ? fgm / fga : 0,
    ftp: fta ? ftm / fta : 0,
    tov: sum('tov'),
    ato: sum('ast') / Math.max(sum('tov'), 0.5),
    fgm,
    ftm,
  }
}

export const fmtCat = (c: Cat, v: number) => (c === 'fgp' || c === 'ftp' ? (v * 100).toFixed(1) : c === 'ato' ? v.toFixed(2) : v.toFixed(1))

/** Rank of `value` (1 = best) among `others` plus itself. */
export function rankAmong(value: number, others: number[], c?: Cat): number {
  const lowerBetter = c !== undefined && LOWER_IS_BETTER.includes(c)
  return others.filter((v) => (lowerBetter ? v < value : v > value)).length + 1
}
