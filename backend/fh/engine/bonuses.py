"""Bonus scoring events per game (D75): double-doubles, triple-doubles and big-game bonuses (Sleeper scores them).

Each is a probability per game played, stored in the projection's per-game line under BONUS_STATS so every points
calculation (values, weekly totals, single games) can weight it like any other stat:
    dd    two of pts / reb / ast / stl / blk at 10+          td    three of them at 10+
    pts40 / pts50   40+ / 50+ points                        reb20 20+ rebounds        ast15 15+ assists
Rate = his own games this season, shrunk toward an estimate from his projected line (each stat normal around its
projection, independent), worth `PRIOR_GAMES` games.
"""

from __future__ import annotations

import math
from typing import Any

BONUS_STATS = ("dd", "td", "pts40", "pts50", "reb20", "ast15")
TENS = ("pts", "reb", "ast", "stl", "blk")
PRIOR_GAMES = 15.0
# Game-to-game spread as a share of the mean (typical NBA values), with a Poisson floor for small counts.
CV = {"pts": 0.38, "reb": 0.45, "ast": 0.5, "stl": 0.8, "blk": 0.9}


def _p_at_least(mean: float, stat: str, line: float) -> float:
    if mean <= 0:
        return 0.0
    sd = max(math.sqrt(mean), CV.get(stat, 0.5) * mean)
    z = (line - 0.5 - mean) / sd  # continuity correction: counts are whole numbers
    return 0.5 * (1 - math.erf(z / math.sqrt(2)))


def _at_least_k(ps: list[float], k: int) -> float:
    """P(at least k successes) for independent events."""
    dist = [1.0] + [0.0] * len(ps)
    for p in ps:
        for j in range(len(ps), 0, -1):
            dist[j] = dist[j] * (1 - p) + dist[j - 1] * p
        dist[0] *= 1 - p
    return sum(dist[k:])


def model_rates(per_game: dict[str, float]) -> dict[str, float]:
    """Bonus probabilities from a projected per-game line alone."""
    tens = [_p_at_least(per_game.get(s, 0.0), s, 10) for s in TENS]
    return {
        "dd": _at_least_k(tens, 2), "td": _at_least_k(tens, 3),
        "pts40": _p_at_least(per_game.get("pts", 0.0), "pts", 40), "pts50": _p_at_least(per_game.get("pts", 0.0), "pts", 50),
        "reb20": _p_at_least(per_game.get("reb", 0.0), "reb", 20), "ast15": _p_at_least(per_game.get("ast", 0.0), "ast", 15),
    }


def game_events(stats: dict[str, float]) -> dict[str, float]:
    """Which bonuses one box score earned (1.0 / 0.0)."""
    n10 = sum(1 for s in TENS if stats.get(s, 0) >= 10)
    pts = stats.get("pts", 0)
    return {"dd": float(n10 >= 2), "td": float(n10 >= 3), "pts40": float(pts >= 40), "pts50": float(pts >= 50),
            "reb20": float(stats.get("reb", 0) >= 20), "ast15": float(stats.get("ast", 0) >= 15)}


def bonus_rates(games: list[dict[str, float]], per_game: dict[str, float], prior_games: float = PRIOR_GAMES) -> dict[str, Any]:
    """Per-game bonus probabilities: his games played (box scores) blended with the projected-line estimate."""
    prior = model_rates(per_game)
    n = len(games)
    hits = {k: 0.0 for k in BONUS_STATS}
    for g in games:
        for k, v in game_events(g).items():
            hits[k] += v
    return {k: round((hits[k] + prior_games * prior[k]) / (n + prior_games), 4) for k in BONUS_STATS}
