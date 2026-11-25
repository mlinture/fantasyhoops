// Player shape as served by the backend (/api/rankings). Stat fields are the projected rest-of-season
// per-game line that the value is built from. Real data now; the old hand-entered sample is gone.
export type Pos = 'PG' | 'SG' | 'SF' | 'PF' | 'C'
export type Injury = 'GTD' | 'OUT'

export interface Player {
  id: string
  name: string
  team: string
  teamColor: string | null
  espnId?: string | null // for the official headshot
  pos: Pos[]
  age: number | null
  gp: number // games played this season
  min: number
  pts: number
  reb: number
  ast: number
  stl: number
  blk: number
  tpm: number
  fgp: number
  fga: number
  ftp: number
  fta: number
  tov: number
  injury?: Injury | null
  injuryStatus: string
  expectedReturn?: string | null // ESPN's projected return date (YYYY-MM-DD) for injured players
  gamesOut?: number | null // team games he's expected to miss
}
