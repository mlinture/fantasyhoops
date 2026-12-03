"""Opponent adjustment for a single game (D72): pace and what the opponent allows.

A player's per-game projection is his line against a typical opponent. Against a specific one, each counting stat is
scaled by
    pace:    1 + (opponent pace − league pace) / his team's pace
    defense: 1 + shrink · (allowed − 1), allowed = what the opponent gives up per possession (team-wide), blended with
             what it gives up per minute to his position group (guards / forwards / centers), each ÷ league average;
             shrink = n / (n + k) pulls it toward average while the opponent has few games.
Makes and attempts use the points factor, so shooting percentages don't move. Only this season's earlier games count.

Backtest (every 2025-26 player-game; 2026-27 held out), fantasy-point error per game: −0.50% / −0.19%; with known
minutes −1.2% / −0.15%. Games marked down more than 4% came in at 0.94× / 0.92× the unadjusted projection.
Second nights of back-to-backs showed no minutes drop among players who played, so they aren't adjusted.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

STATS = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov")
SHOOTING = ("fgm", "fga", "ftm", "fta")  # follow the points factor
GROUP = {"PG": "G", "SG": "G", "G": "G", "SF": "F", "PF": "F", "F": "F", "C": "C"}


def group_of(positions: list[str] | None) -> str:
    for p in positions or []:
        if p in GROUP:
            return GROUP[p]
    return "F"


@dataclass
class Line:
    """One player's box score line, for the tables."""
    game_id: int
    team: str
    minutes: float
    stats: dict[str, float]  # STATS + fga, fta, oreb
    group: str


@dataclass
class MatchupTable:
    pace: dict[str, float] = field(default_factory=dict)  # team -> average pace of its games
    league_pace: float = 0.0
    games: dict[str, int] = field(default_factory=dict)  # team -> games played
    allowed: dict[str, dict[str, float]] = field(default_factory=dict)  # team -> stat -> allowed ÷ league (per possession)
    allowed_group: dict[tuple[str, str], dict[str, float]] = field(default_factory=dict)  # (team, group) -> per minute ÷ league


def build_table(lines: list[Line]) -> MatchupTable:
    """Tables from finished games (each game needs both teams' lines)."""
    by_game: dict[int, list[Line]] = defaultdict(list)
    for ln in lines:
        by_game[ln.game_id].append(ln)
    paces: dict[str, list[float]] = defaultdict(list)
    allowed: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    allowed_poss: dict[str, float] = defaultdict(float)
    g_stats: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))
    g_min: dict[tuple[str, str], float] = defaultdict(float)
    lg: dict[str, float] = defaultdict(float)
    lg_g: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    lg_gmin: dict[str, float] = defaultdict(float)
    lg_poss = 0.0
    all_paces = []
    for gl in by_game.values():
        teams = {ln.team for ln in gl}
        if len(teams) != 2:
            continue
        poss = {t: sum(ln.stats.get("fga", 0) + 0.44 * ln.stats.get("fta", 0) - ln.stats.get("oreb", 0) + ln.stats.get("tov", 0)
                       for ln in gl if ln.team == t) for t in teams}
        minutes = sum(ln.minutes for ln in gl) / 2  # one team's player-minutes (240 in regulation)
        pace = sum(poss.values()) / 2 * 48 / max(48.0, minutes / 5)
        all_paces.append(pace)
        for t in teams:
            o = next(x for x in teams if x != t)
            paces[t].append(pace)
            allowed_poss[o] += poss[t]
            lg_poss += poss[t]
        for ln in gl:
            o = next(x for x in teams if x != ln.team)
            g_min[(o, ln.group)] += ln.minutes
            lg_gmin[ln.group] += ln.minutes
            for k in STATS:
                v = ln.stats.get(k, 0.0)
                allowed[o][k] += v
                lg[k] += v
                g_stats[(o, ln.group)][k] += v
                lg_g[ln.group][k] += v
    t = MatchupTable()
    if not all_paces or lg_poss <= 0:
        return t
    t.league_pace = sum(all_paces) / len(all_paces)
    t.pace = {k: sum(v) / len(v) for k, v in paces.items()}
    t.games = {k: len(v) for k, v in paces.items()}
    t.allowed = {o: {k: (a[k] / allowed_poss[o]) / (lg[k] / lg_poss) if lg[k] and allowed_poss[o] else 1.0 for k in STATS}
                 for o, a in allowed.items()}
    t.allowed_group = {key: {k: (a[k] / g_min[key]) / (lg_g[key[1]][k] / lg_gmin[key[1]])
                             if g_min[key] and lg_g[key[1]][k] and lg_gmin[key[1]] else 1.0 for k in STATS}
                       for key, a in g_stats.items()}
    return t


def factors(t: MatchupTable | None, team: str | None, opp: str | None, group: str, cfg: dict[str, Any]) -> dict[str, float]:
    """Per-stat multipliers for one game of a `team` player in `group` against `opp` (all 1.0 when unknown)."""
    if not t or not team or not opp or not cfg.get("enabled", True):
        return {}
    n = t.games.get(opp, 0)
    if n < int(cfg.get("min_games", 5)) or team not in t.pace or opp not in t.pace or not t.league_pace:
        return {}
    pace = 1 + float(cfg.get("pace_weight", 1.0)) * (t.pace[opp] - t.league_pace) / t.pace[team]
    shrink = n / (n + float(cfg.get("defense_k", 25)))
    share = float(cfg.get("position_share", 0.5))
    wd = float(cfg.get("defense_weight", 1.0))
    cap = float(cfg.get("max_change", 0.15))
    team_def = t.allowed.get(opp, {})
    grp_def = t.allowed_group.get((opp, group), {})
    out = {}
    for k in STATS:
        d = (1 - share) * team_def.get(k, 1.0) + share * grp_def.get(k, team_def.get(k, 1.0))
        f = pace * (1 + wd * shrink * (d - 1))
        out[k] = max(1 - cap, min(1 + cap, f))
    for k in SHOOTING:
        out[k] = out["pts"]
    return out
