// Official ESPN images: player headshots and team logos.

// ESPN's logo files use its own short codes for a few teams.
const ESPN_LOGO_CODE: Record<string, string> = { GSW: 'gs', NYK: 'ny', SAS: 'sa', NOP: 'no', UTA: 'utah', WAS: 'wsh' }
export const teamLogo = (team: string) =>
  team && team !== 'FA' ? `https://a.espncdn.com/i/teamlogos/nba/500/${ESPN_LOGO_CODE[team] ?? team.toLowerCase()}.png` : null
export const headshot = (espnId?: string | null) =>
  espnId ? `https://a.espncdn.com/i/headshots/nba/players/full/${espnId}.png` : null
