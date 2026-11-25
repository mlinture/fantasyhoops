"""Projection backtests (brief Phase 6). Pure functions.

For each cutoff date D: project every player from games before D (plus the prior season), then compare the
projected per-game line with what the player actually averaged after D. Baselines: season-to-date average and
last-10-games average. Error is RMSE per stat, plus a scale-free summary (RMSE ÷ the stat's spread across
players) so stats with different units can be averaged.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .projections import Baseline, GameLine, PriorSeason, ProjectionInput, build_baseline, project

STATS = ("min", "pts", "reb", "ast", "stl", "blk", "fg3m", "tov")
PCTS = ("fg_pct", "ft_pct")


@dataclass
class PlayerSeason:
    player_id: int
    logs: list[GameLine]  # every game the player played (minutes > 0), whole season
    prior: PriorSeason | None
    team_dates: dict[str, list[date]] | None = None  # every team's game dates that season (shared), for absences


@dataclass
class Sample:
    player_id: int
    predicted: dict[str, float]
    actual: dict[str, float]
    weight_after: float  # games after the cutoff (more games = more reliable actual)
    att_after: dict[str, float]  # FGA / FTA after the cutoff, for percentage weighting
    avail_pred: float | None = None  # projected share of team games played
    avail_act: float | None = None  # actual share after the cutoff
    flags: tuple[str, ...] = ()  # role signals that fired (ramp, role)


@dataclass
class Result:
    method: str
    cutoff: date
    rmse: dict[str, float]
    n: int
    normalized: float  # mean over stats of RMSE / cross-player SD of the actuals
    detail: dict[str, Any] = field(default_factory=dict)


def per_game(logs: list[GameLine]) -> dict[str, float]:
    n = len(logs) or 1
    out = {k: sum(g.stats.get(k, 0.0) for g in logs) / n for k in STATS if k != "min"}
    out["min"] = sum(g.minutes for g in logs) / n
    fga, fta = sum(g.stats.get("fga", 0.0) for g in logs), sum(g.stats.get("fta", 0.0) for g in logs)
    out["fg_pct"] = sum(g.stats.get("fgm", 0.0) for g in logs) / fga if fga else 0.0
    out["ft_pct"] = sum(g.stats.get("ftm", 0.0) for g in logs) / fta if fta else 0.0
    return out


def samples(players: list[PlayerSeason], cutoff: date, method: str, cfg: dict[str, Any], baseline: Baseline,
            min_before: int, min_after: int) -> list[Sample]:
    out = []
    for ps in players:
        before = [g for g in ps.logs if g.game_date < cutoff]
        after = [g for g in ps.logs if g.game_date >= cutoff]
        if len(before) < min_before or len(after) < min_after:
            continue
        team = before[-1].team
        all_dates = (ps.team_dates or {}).get(team or "", [])
        td_before = [d for d in all_dates if d < cutoff]
        td_after = [d for d in all_dates if d >= cutoff]
        flags: tuple[str, ...] = ()
        avail_pred = None
        if method == "season_to_date":
            pred = per_game(before)
            avail_pred = len(before) / len(td_before) if td_before else None
        elif method == "last_10":
            pred = per_game(sorted(before, key=lambda g: g.game_date)[-10:])
        else:
            inp = ProjectionInput(ps.player_id, before, ps.prior, "healthy", team_games_played=len(td_before) or len(before),
                                  team_games_remaining=len(after), team_dates=td_before or None)
            pr = project(inp, baseline, cfg)
            pred = pr.per_game
            avail_pred = pr.availability_rate
            flags = tuple(k for k in ("ramp", "role") if k in (pr.detail.get("minutes") or {}))
        act = per_game(after)
        att = {"fg_pct": sum(g.stats.get("fga", 0.0) for g in after), "ft_pct": sum(g.stats.get("fta", 0.0) for g in after)}
        played_after = sum(1 for g in after if g.team == team)
        avail_act = min(1.0, played_after / len(td_after)) if td_after else None
        out.append(Sample(ps.player_id, pred, act, len(after), att, avail_pred, avail_act, flags))
    return out


def score(method: str, cutoff: date, ss: list[Sample]) -> Result:
    rmse, spreads = {}, {}
    for k in STATS + PCTS:
        if k in PCTS:
            w = [s.att_after[k] for s in ss]
        else:
            w = [s.weight_after for s in ss]
        tw = sum(w) or 1.0
        err = sum(wi * (s.predicted.get(k, 0.0) - s.actual[k]) ** 2 for wi, s in zip(w, ss)) / tw
        mean = sum(wi * s.actual[k] for wi, s in zip(w, ss)) / tw
        var = sum(wi * (s.actual[k] - mean) ** 2 for wi, s in zip(w, ss)) / tw
        rmse[k] = math.sqrt(err)
        spreads[k] = math.sqrt(var) or 1.0
    normalized = sum(rmse[k] / spreads[k] for k in rmse) / len(rmse)
    av = [(s.avail_pred, s.avail_act) for s in ss if s.avail_pred is not None and s.avail_act is not None]
    detail = {"avail_rmse": round(math.sqrt(sum((p - a) ** 2 for p, a in av) / len(av)), 4) if av else None}
    for flag in ("ramp", "role"):
        sub = [s for s in ss if flag in s.flags]
        if sub:
            detail[f"{flag}_n"] = len(sub)
            detail[f"{flag}_min_rmse"] = round(math.sqrt(sum((s.predicted["min"] - s.actual["min"]) ** 2 for s in sub) / len(sub)), 3)
            detail[f"{flag}_players"] = [s.player_id for s in sub]
    return Result(method, cutoff, {k: round(v, 4) for k, v in rmse.items()}, len(ss), round(normalized, 5), detail)


def run(players: list[PlayerSeason], cutoffs: list[date], cfg: dict[str, Any], methods=("blend", "season_to_date", "last_10"),
        min_before: int = 5, min_after: int = 10) -> list[Result]:
    nb = cfg["projection"]["no_prior"]
    baseline = build_baseline([p.prior for p in players if p.prior], nb["baseline_min_minutes"], nb["minutes_per_game"])
    out = []
    for d in cutoffs:
        for m in methods:
            out.append(score(m, d, samples(players, d, m, cfg, baseline, min_before, min_after)))
    return out


def with_params(cfg: dict[str, Any], alpha: float, k_scale: float, recent_games: int | None = None,
                alpha_minutes: float | None = None) -> dict[str, Any]:
    c = copy.deepcopy(cfg)
    c["projection"]["alpha"] = alpha
    if alpha_minutes is not None:
        c["projection"]["alpha_minutes"] = alpha_minutes
    c["projection"]["k"] = {k: v * k_scale for k, v in cfg["projection"]["k"].items()}
    c["projection"]["k_attempts"] = {k: v * k_scale for k, v in cfg["projection"]["k_attempts"].items()}
    if recent_games:
        c["projection"]["recent_games"] = recent_games
    return c


def tune(players: list[PlayerSeason], tune_cutoffs: list[date], cfg: dict[str, Any], alphas: list[float], k_scales: list[float],
         recent: list[int]) -> list[tuple[float, float, int, float]]:
    """Grid search on the tuning cutoffs. Returns (alpha, k_scale, recent_games, mean normalized error), best first."""
    grid = []
    for a in alphas:
        for ks in k_scales:
            for rg in recent:
                res = run(players, tune_cutoffs, with_params(cfg, a, ks, rg), methods=("blend",))
                grid.append((a, ks, rg, sum(r.normalized for r in res) / len(res)))
    return sorted(grid, key=lambda g: g[3])


def tune_minutes_alpha(players: list[PlayerSeason], tune_cutoffs: list[date], cfg: dict[str, Any], alphas: list[float]) -> list[tuple[float, float]]:
    """Second stage: the minutes recency weight, chosen on minutes RMSE alone. Returns (alpha_minutes, rmse), best first."""
    out = []
    for a in alphas:
        c = copy.deepcopy(cfg)
        c["projection"]["alpha_minutes"] = a
        res = run(players, tune_cutoffs, c, methods=("blend",))
        out.append((a, sum(r.rmse["min"] for r in res) / len(res)))
    return sorted(out, key=lambda t: t[1])
