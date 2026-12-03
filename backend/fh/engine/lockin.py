"""Lock-in weeks (D75): only one game per player counts each week.

In a lock-in points league (Sleeper's default) a starter's week is one game: after any of his games the manager may
lock that score in (irrevocably), and a player never locked scores his team's last game of the week, even a game he
sits out (0). So a player's week is an optimal-stopping problem over his remaining games:

    last game:      V = p·μ
    earlier game k: lock if his score ≥ V_after (the expected value of passing); V = p·E[max(X, V_after)] + (1−p)·V_after

X ~ Normal(μ, (shrink·σ)²), with σ his game-to-game fantasy-point spread. The shrink (config, 0.65) was calibrated on
player-weeks: with it, predicted locked scores matched what the threshold rule actually banked (−1.9% on 2025-26,
+1.4% held out on 2026-27); the raw σ overstates how often a big game comes. A team's week is the sum over the
starting slots filled by the players with the highest V (checked against simulated weeks with slot rotation: −0.1%).
Variance follows the same thresholds under the full σ (what the score actually does game to game).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache


def _phi(z: float) -> float:
    return math.exp(-z * z / 2) / math.sqrt(2 * math.pi)


def _Phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


@dataclass
class Game:
    day: object  # date
    p: float  # chance he plays
    mu: float  # expected fantasy points if he plays
    sd: float  # game-to-game spread (full)


@dataclass
class Plan:
    value: float  # expected locked score
    var: float
    thresholds: list[float | None] = field(default_factory=list)  # per remaining game: lock if score ≥ this (None = last game, counts as is)
    lock_now: bool | None = None  # a score already on the board: lock it (True), keep going (False), None = none to decide
    current: float | None = None
    locked: bool = False


def _above(mu: float, sd: float, c: float) -> tuple[float, float, float]:
    """For X ~ N(mu, sd²): P(X > c), E[X; X > c], E[X²; X > c]."""
    if sd <= 1e-9:
        hit = 1.0 if mu > c else 0.0
        return hit, hit * mu, hit * mu * mu
    d = (mu - c) / sd
    pr = _Phi(d)
    m1 = mu * pr + sd * _phi(d)
    m2 = (mu * mu + sd * sd) * pr + sd * _phi(d) * (mu + c)
    return pr, m1, m2


def plan_player(games: list[Game], shrink: float, current: float | None = None, locked: bool = False,
                cv: float | None = None) -> Plan:
    """His expected locked score for the rest of the week. `current` = a score already on the board that can still be
    locked (his latest game, before his next tips off); `locked` = it is locked. `cv`: lock decisions use cv × mean as
    the spread for everyone (each Game's own sd then only sets the variance of the result)."""
    if locked and current is not None:
        return Plan(current, 0.0, [], None, current, True)
    if not games:
        v = current or 0.0  # nothing left: the latest game counts
        return Plan(v, 0.0, [], None, current)
    last = games[-1]
    v = last.p * last.mu
    mt, m2 = v, last.p * (last.mu ** 2 + last.sd ** 2)  # mean and second moment of what actually happens
    thr: list[float | None] = [None]
    for g in reversed(games[:-1]):
        c = v
        dec_sd = (cv * g.mu) if cv is not None else g.sd
        pr_e, m1_e, _ = _above(g.mu, shrink * dec_sd, c)  # decision value: calibrated spread
        pr_t, m1_t, m2_t = _above(g.mu, g.sd, c)  # what actually happens under the same threshold
        mt, m2 = (g.p * (m1_t + (1 - pr_t) * mt) + (1 - g.p) * mt,
                  g.p * (m2_t + (1 - pr_t) * m2) + (1 - g.p) * m2)
        v = g.p * (m1_e + (1 - pr_e) * c) + (1 - g.p) * c
        thr.insert(0, round(c, 2))
    lock_now = None
    if current is not None:
        lock_now = current >= v
        if lock_now:
            return Plan(current, 0.0, thr, True, current)
    return Plan(v, max(m2 - mt * mt, 0.0), thr, lock_now, current)


def week_factor(games: float, p: float, cv: float, shrink: float) -> float:
    """Expected locked score of a typical week ÷ his per-game mean, when his spread is `cv` × mean: what one week
    of his is worth in a lock-in league (for rest-of-season values). Fractional game counts interpolate."""
    return _week_factor(round(games, 2), round(p, 2), round(cv, 2), round(shrink, 3))


@lru_cache(maxsize=4096)
def _week_factor(games: float, p: float, cv: float, shrink: float) -> float:
    def f(n: int) -> float:
        return plan_player([Game(i, p, 1.0, cv) for i in range(n)], shrink).value if n > 0 else 0.0
    lo = int(math.floor(games))
    frac = games - lo
    return f(lo) * (1 - frac) + f(lo + 1) * frac if frac else f(lo)
