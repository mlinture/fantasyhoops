"""Daily lineup optimization (brief §6.1). Pure functions.

Each day is an assignment problem: rostered players who have an NBA game that day × the league's starting slot
instances, maximizing expected value subject to position eligibility. Solved exactly with the Hungarian
algorithm (scipy's linear_sum_assignment). Filling a slot always beats leaving it empty (counting stats only
accumulate), and among full lineups the highest total expected value wins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
from scipy.optimize import linear_sum_assignment

FILL_BONUS = 1e6  # makes "more slots filled" dominate "higher value"
FORBIDDEN = -1e12


@dataclass
class LineupPlayer:
    player_id: int
    positions: list[str]
    nba_team: str | None
    value: float  # per-game value used to choose starters (z-sum or fantasy points)
    p_default: float = 1.0  # probability of playing a scheduled game
    p_by_day: dict[date, float] = field(default_factory=dict)  # overrides (e.g. Out for the next few games)
    on_ir: bool = False

    def p(self, day: date) -> float:
        return self.p_by_day.get(day, self.p_default)


def slot_instances(starting_slots: dict[str, int]) -> list[str]:
    return [s for s, n in starting_slots.items() for _ in range(n)]


def eligible(player: LineupPlayer, slot: str, eligibility: dict[str, list[str]]) -> bool:
    allowed = eligibility.get(slot)
    return allowed is not None and any(p in allowed for p in player.positions)


def optimize_day(
    candidates: list[LineupPlayer], day: date, starting_slots: dict[str, int], eligibility: dict[str, list[str]],
) -> dict[int, str]:
    """Return {player_id: slot} for the day's starters. Candidates must already be filtered to players with a
    game that day and not on IR."""
    slots = slot_instances(starting_slots)
    if not candidates or not slots:
        return {}
    w = np.full((len(candidates), len(slots)), FORBIDDEN)
    for i, pl in enumerate(candidates):
        ev = pl.value * pl.p(day)
        for j, s in enumerate(slots):
            if eligible(pl, s, eligibility) and pl.p(day) > 0:
                w[i, j] = FILL_BONUS + ev
    rows, cols = linear_sum_assignment(w, maximize=True)
    return {candidates[r].player_id: slots[c] for r, c in zip(rows, cols) if w[r, c] > FORBIDDEN / 2}


@dataclass
class WeekLineups:
    starts: dict[int, float]  # expected started games per player (probability-weighted)
    scheduled: dict[int, int]  # NBA games on the schedule per player this week
    daily: dict[date, dict[int, str]]  # chosen lineup per day


def optimize_week(
    roster: list[LineupPlayer],
    days: list[date],
    teams_playing: dict[date, set[str]],
    starting_slots: dict[str, int],
    eligibility: dict[str, list[str]],
    weekly_games_limit: int | None = None,
) -> WeekLineups:
    starts: dict[int, float] = {p.player_id: 0.0 for p in roster}
    scheduled: dict[int, int] = {p.player_id: 0 for p in roster}
    daily: dict[date, dict[int, str]] = {}
    used = 0.0
    by_id = {p.player_id: p for p in roster}
    for day in days:
        playing = teams_playing.get(day, set())
        cands = [p for p in roster if not p.on_ir and p.nba_team in playing]
        for p in cands:
            scheduled[p.player_id] += 1
        lineup = optimize_day(cands, day, starting_slots, eligibility)
        if weekly_games_limit is not None:
            # Games-started cap (sequential, as a manager would hit it): keep the day's best starters until the cap.
            remaining = weekly_games_limit - used
            if remaining <= 0:
                lineup = {}
            else:
                ordered = sorted(lineup, key=lambda pid: -by_id[pid].value * by_id[pid].p(day))
                kept, total = {}, 0.0
                for pid in ordered:
                    if total + by_id[pid].p(day) > remaining + 1e-9:
                        break
                    kept[pid] = lineup[pid]
                    total += by_id[pid].p(day)
                lineup = kept
        for pid in lineup:
            starts[pid] += by_id[pid].p(day)
            used += by_id[pid].p(day)
        daily[day] = lineup
    return WeekLineups(starts, scheduled, daily)
