"""Teammate minutes (DECISIONS D67): when a rotation player misses games, his minutes go to the teammates who play
his position; when one comes back or arrives, they lose some.

Each player's projection is built from his own games, so it already reflects how often each teammate played next to
him. Only the change from that matters: for teammate A,

    change = (share of the player's games A played in) − (A's expected presence from here)

A positive change (A newly out, or traded away) frees `absent_share` of A's minutes per game; a negative one larger
than `return_threshold` (A back from a long absence, or new to the team) takes back `return_share` of them. The
minutes are split among the teammates expected to play, weighted by position closeness × m × (40 − m) / 40 (m = the
teammate's projected minutes: rotation players absorb most; starters already near 40 have little room).

Backtested on every 2025-26 game (tuned) and the 2026-27 games so far (held out): minutes error −3.9% / −4.4%,
fantasy-point error −1.6% / −0.9%. Per-minute production does NOT rise with a teammate out (raising it made fantasy
points worse), and a player's own with/without splits were too noisy to beat this.

Only teammates who played in at least `recent_games_present` of the team's last 5 games count as newly absent: a
long absence is already in the player's recent games, which the projection weights more.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

POS_INDEX = {"PG": 0.0, "SG": 1.0, "SF": 2.0, "PF": 3.0, "C": 4.0, "G": 0.5, "F": 2.5, "GF": 1.5, "FC": 3.5}


@dataclass
class Mate:
    player_id: int
    name: str
    positions: list[str]
    mpg: float  # projected minutes per game played
    present_ros: float  # expected share of the team's remaining games he plays
    present_near: float  # expected share of the team's games in the next week he plays
    status: str = "healthy"
    recent: bool = True  # played in enough of the team's last 5 games to count as newly absent
    on_team: bool = True  # False: gone (traded / waived) but still in teammates' games
    shares: dict[int, float] = field(default_factory=dict)  # teammate id -> share of THIS player's games they played in
    games: int = 0  # this player's games with the team (his own shares need a few)


def closeness(a: list[str], b: list[str], weights: list[float]) -> float:
    xa = [POS_INDEX[p] for p in a if p in POS_INDEX] or [2.0]
    xb = [POS_INDEX[p] for p in b if p in POS_INDEX] or [2.0]
    d = min(abs(x - y) for x in xa for y in xb)
    return weights[0] if d < 0.75 else weights[1] if d < 1.75 else weights[2] if d < 2.75 else weights[3]


def _room(m: float) -> float:
    return max(0.0, m) * max(0.0, 40.0 - m) / 40.0


def teammate_minutes(team: list[Mate], tc: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Minutes change per game for each player on the team, over the rest of the season and the next week.

    Returns {player_id: {"ros": +min, "near": +min, "because": [{player_id, name, status, ros, near}]}} for players
    with any change."""
    absent_share = float(tc.get("absent_share", 0.5))
    return_share = float(tc.get("return_share", 0.25))
    return_threshold = float(tc.get("return_threshold", 0.25))
    min_absent = float(tc.get("min_change", 0.1))
    min_mpg = float(tc.get("min_minutes", 12.0))
    min_games = int(tc.get("min_games", 5))
    cap = float(tc.get("max_minutes", 42.0))
    weights = list(tc.get("position_weights", [1.0, 0.5, 0.2, 0.05]))

    receivers = [p for p in team if p.on_team and p.games >= min_games]
    sources = [a for a in team if a.mpg >= min_mpg]
    out: dict[int, dict[str, Any]] = {}
    for horizon in ("ros", "near"):
        for a in sources:
            presence = a.present_ros if horizon == "ros" else a.present_near
            if not a.on_team:
                presence = 0.0
            w = {p.player_id: closeness(p.positions, a.positions, weights) * _room(p.mpg)
                 * (p.present_ros if horizon == "ros" else p.present_near)
                 for p in receivers if p.player_id != a.player_id}
            tot = sum(w.values())
            if tot <= 0:
                continue
            for p in receivers:
                if p.player_id == a.player_id or not w.get(p.player_id):
                    continue
                change = p.shares.get(a.player_id, 0.0) - presence
                if change >= min_absent and a.recent:
                    delta = absent_share * a.mpg * change * w[p.player_id] / tot
                elif change <= -return_threshold:
                    delta = return_share * a.mpg * change * w[p.player_id] / tot
                else:
                    continue
                if abs(delta) < 0.05:
                    continue
                rec = out.setdefault(p.player_id, {"ros": 0.0, "near": 0.0, "because": {}})
                rec[horizon] += delta
                b = rec["because"].setdefault(a.player_id, {"player_id": a.player_id, "name": a.name, "status": a.status,
                                                            "on_team": a.on_team, "ros": 0.0, "near": 0.0})
                b[horizon] += delta
    by_id = {p.player_id: p for p in team}
    for pid, rec in out.items():
        m = by_id[pid].mpg
        for h in ("ros", "near"):
            rec[h] = round(max(-m, min(cap - m, rec[h])), 2)
        rec["because"] = sorted(({**b, "ros": round(b["ros"], 2), "near": round(b["near"], 2)} for b in rec["because"].values()),
                                key=lambda b: -abs(b["near"]) - abs(b["ros"]))
    return out
