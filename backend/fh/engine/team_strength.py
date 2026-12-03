"""Team projections, head-to-head probabilities, all-play and power rankings (brief §6.2–6.4). Pure functions."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .bonuses import BONUS_STATS
from .valuation import LOWER_IS_BETTER, PROJ_KEY

# Stats a weekly team total is built from. FG%/FT% come from makes / attempts. Bonus events (D75) are per-game
# probabilities; they only carry weight in leagues that score them.
COUNTING = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta") + BONUS_STATS
# Used only when a player has no stored game-to-game SD: never treat a projection as certain.
FALLBACK_CV = 0.6


@dataclass
class TeamWeek:
    """A team's projected (or actual) week: mean and variance per scoring stat."""
    mean: dict[str, float]
    var: dict[str, float]
    detail: dict[str, Any] = field(default_factory=dict)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def category_value(totals: dict[str, float], cat: str) -> float:
    """Team-level value of a category from summed counting stats."""
    if cat == "fgp":
        return totals["fgm"] / totals["fga"] if totals.get("fga") else 0.0
    if cat == "ftp":
        return totals["ftm"] / totals["fta"] if totals.get("fta") else 0.0
    if cat == "ato":
        return totals["ast"] / max(totals["tov"], 0.5)
    return totals[PROJ_KEY.get(cat, cat)]


def project_team_week(
    starts: dict[int, float],
    per_game: dict[int, dict[str, float]],
    sd: dict[int, dict[str, float]],
    cats: list[str],
    weights: dict[str, float] | None,
) -> TeamWeek:
    """Sum expected starts × per-game projections. Variances add across independent games.

    Percentages use a binomial shooting-noise variance: Σ attempts·p(1−p) / (Σ attempts)².
    """
    tot = {k: 0.0 for k in COUNTING}
    var = {k: 0.0 for k in COUNTING}
    shoot_var = {"fgp": 0.0, "ftp": 0.0}
    for pid, n in starts.items():
        if n <= 0:
            continue
        pg, s = per_game[pid], sd.get(pid, {})
        for k in COUNTING:
            tot[k] += n * pg.get(k, 0.0)
            x = pg.get(k, 0.0)
            game_sd = math.sqrt(x * (1 - x)) if k in BONUS_STATS else s.get(k, FALLBACK_CV * x)
            var[k] += n * game_sd ** 2
        for c, (m, a) in {"fgp": ("fgm", "fga"), "ftp": ("ftm", "fta")}.items():
            att = n * pg.get(a, 0.0)
            p = pg.get(m, 0.0) / pg[a] if pg.get(a) else 0.0
            shoot_var[c] += att * p * (1 - p)

    mean, v = {}, {}
    for c in cats:
        mean[c] = category_value(tot, c)
        if c in ("fgp", "ftp"):
            att = tot["fga" if c == "fgp" else "fta"]
            v[c] = shoot_var[c] / att**2 if att else 0.0
        elif c == "ato":
            # delta method on ast / tov
            a_, t_ = tot["ast"], max(tot["tov"], 0.5)
            v[c] = var["ast"] / t_**2 + (a_**2) * var["tov"] / t_**4
        else:
            v[c] = var[PROJ_KEY.get(c, c)]
    if weights:
        key = lambda k: PROJ_KEY.get(k, k)  # noqa: E731
        mean["fpts"] = sum(tot[key(k)] * w for k, w in weights.items() if key(k) in tot)
        v["fpts"] = sum(var[key(k)] * w * w for k, w in weights.items() if key(k) in var)
    return TeamWeek(mean, v, {"totals": tot, "games": sum(starts.values())})


def p_beats(a: TeamWeek, b: TeamWeek, cat: str) -> float:
    """P(team A beats team B in one category / in points), normal approximation."""
    diff = a.mean[cat] - b.mean[cat]
    if cat in LOWER_IS_BETTER:
        diff = -diff
    sd = math.sqrt(a.var.get(cat, 0.0) + b.var.get(cat, 0.0))
    if sd < 1e-12:
        return 1.0 if diff > 0 else 0.0 if diff < 0 else 0.5
    return _norm_cdf(diff / sd)


def poisson_binomial(ps: list[float]) -> np.ndarray:
    """Distribution of the number of successes for independent trials with probabilities ps."""
    dist = np.zeros(len(ps) + 1)
    dist[0] = 1.0
    for p in ps:
        dist[1:] = dist[1:] * (1 - p) + dist[:-1] * p
        dist[0] *= 1 - p
    return dist


@dataclass
class MatchupOdds:
    exp_cat_wins: float  # categories leagues: expected categories won by A (each_category scoring)
    p_win: float  # probability A wins the matchup (most-categories / points), ties counted as half
    cat_probs: dict[str, float]


def matchup_odds(a: TeamWeek, b: TeamWeek, scoring_type: str, cats: list[str]) -> MatchupOdds:
    if scoring_type == "points":
        p = p_beats(a, b, "fpts")
        return MatchupOdds(p, p, {"fpts": p})
    probs = {c: p_beats(a, b, c) for c in cats}
    dist = poisson_binomial(list(probs.values()))
    n = len(cats)
    p_win = float(dist[(n // 2) + 1:].sum() + (0.5 * dist[n // 2] if n % 2 == 0 else 0.0))
    return MatchupOdds(float(sum(probs.values())), p_win, probs)


def league_average(weeks: list[TeamWeek], cats: list[str]) -> TeamWeek:
    keys = list(weeks[0].mean)
    return TeamWeek({k: float(np.mean([w.mean[k] for w in weeks])) for k in keys},
                    {k: float(np.mean([w.var.get(k, 0.0) for w in weeks])) for k in keys})


def all_play(scores: dict[int, dict[str, float]], scoring_type: str, cats: list[str], each_category: bool = True) -> dict[int, dict[str, int]]:
    """One week's all-play: each team against every other team (removes schedule luck, brief §6.4).

    Categories: each category is a W/L/T against each opponent. Points / most-categories: one W/L/T per opponent.
    """
    out = {t: {"w": 0, "l": 0, "t": 0} for t in scores}
    teams = list(scores)
    for i, a in enumerate(teams):
        for b in teams[i + 1:]:
            res = compare(scores[a], scores[b], scoring_type, cats, each_category)
            out[a]["w"] += res["a"]; out[a]["l"] += res["b"]; out[a]["t"] += res["t"]  # noqa: E702
            out[b]["w"] += res["b"]; out[b]["l"] += res["a"]; out[b]["t"] += res["t"]  # noqa: E702
    return out


def compare(a: dict[str, float], b: dict[str, float], scoring_type: str, cats: list[str], each_category: bool = True) -> dict[str, int]:
    """Actual result of A vs B. Returns wins for a, wins for b, ties — per category or for the matchup."""
    if scoring_type == "points":
        return {"a": int(a["fpts"] > b["fpts"]), "b": int(b["fpts"] > a["fpts"]), "t": int(a["fpts"] == b["fpts"])}
    wa = wb = t = 0
    for c in cats:
        x, y = a[c], b[c]
        if c in LOWER_IS_BETTER:
            x, y = -x, -y
        if abs(x - y) < 1e-9:
            t += 1
        elif x > y:
            wa += 1
        else:
            wb += 1
    if each_category:
        return {"a": wa, "b": wb, "t": t}
    return {"a": int(wa > wb), "b": int(wb > wa), "t": int(wa == wb)}


def win_pct(rec: dict[str, int]) -> float:
    g = rec["w"] + rec["l"] + rec["t"]
    return (rec["w"] + 0.5 * rec["t"]) / g if g else 0.5


def power_scores(
    records: dict[int, dict[str, int]], all_play_records: dict[int, dict[str, int]], projected: dict[int, float],
    weights: dict[str, float], weeks_done: int, regular_weeks: int,
) -> dict[int, dict[str, float]]:
    """Blend actual record, all-play record and projected strength (brief §6.4). Record and all-play weights grow
    with completed weeks (no games → only projections count); the projected weight absorbs the rest."""
    ramp = min(1.0, weeks_done / max(1.0, regular_weeks / 2))
    w_rec, w_ap = weights["record"] * ramp, weights["all_play"] * ramp
    w_proj = 1.0 - w_rec - w_ap
    out = {}
    for t in projected:
        r, ap, pr = win_pct(records[t]), win_pct(all_play_records[t]), projected[t]
        out[t] = {"score": w_rec * r + w_ap * ap + w_proj * pr, "record_pct": r, "all_play_pct": ap, "projected": pr,
                  "w_record": w_rec, "w_all_play": w_ap, "w_projected": w_proj}
    return out
