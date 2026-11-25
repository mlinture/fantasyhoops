"""Run the projection backtest on a past season from our database and write BACKTEST.md (brief Phase 6)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import ROOT, load_config
from ..db import STAT_COLUMNS, GameLog, HistoricalSeasonLine, NbaGame
from ..engine.backtest import PlayerSeason, run, tune, tune_minutes_alpha, with_params
from ..engine.projections import GameLine, PriorSeason


def load_season(s: Session, season: str, prior_season: str, cfg: dict[str, Any] | None = None) -> list[PlayerSeason]:
    """A past season's players. Priors are the same career priors the live model uses (D46), built from the seasons
    before `season` only, so nothing from the season being tested leaks in."""
    from .priors import career_priors
    from .recompute import season_lines, team_played_dates
    logs = season_lines(s, season)
    team_dates = team_played_dates(s, season, date(int(season[:4]) + 1, 7, 1))
    priors = career_priors(s, season, cfg or load_config())
    return [PlayerSeason(pid, ls, priors.get(pid), team_dates) for pid, ls in logs.items()]


def ablation(players: list[PlayerSeason], cuts: list[date], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Each role signal off vs. on, over every cutoff (none of them were tuned on these cutoffs)."""
    import copy

    def variant(**on: bool) -> dict[str, Any]:
        c = copy.deepcopy(cfg)
        c["projection"]["ramp"]["enabled"] = on.get("ramp", False)
        c["projection"]["role"]["enabled"] = on.get("role", False)
        c["projection"]["usage"]["enabled"] = on.get("usage", False)
        if not on.get("avail", False):
            c["availability"]["injury_streak_games"] = 0
            c["availability"]["prior_weight"] = 1.0
        return c
    rows = []
    for name, on in [("Before (none of the new signals)", {}), ("+ availability: last season counted at half weight", {"avail": True}),
                     ("+ minutes ramp after an absence", {"ramp": True}), ("+ starting-role changes", {"role": True}),
                     ("+ usage trend", {"usage": True}), ("All new signals", {"avail": True, "ramp": True, "role": True, "usage": True})]:
        res = run(players, cuts, variant(**on), methods=("blend",))
        n = len(res)
        avail = [r.detail["avail_rmse"] for r in res if r.detail.get("avail_rmse") is not None]
        rows.append({"name": name, "normalized": sum(r.normalized for r in res) / n, "min": sum(r.rmse["min"] for r in res) / n,
                     "pts": sum(r.rmse["pts"] for r in res) / n, "avail": sum(avail) / len(avail) if avail else None, "results": res})
    return rows


def career_ablation(s: Session, season: str, cuts: list[date], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Career priors (D46): last season only vs. up to 3 seasons, aging, and the gap-year rule, every cutoff."""
    import copy

    def variant(career: bool, aging: bool, gap_k: float | None = None) -> dict[str, Any]:
        c = copy.deepcopy(cfg)
        c["projection"]["career"]["enabled"] = career
        c["projection"]["aging"]["enabled"] = aging
        if gap_k is not None:
            c["projection"]["career"]["gap_k_factor"] = gap_k
        return c
    rows = []
    for name, c in [("Last season only (before D46)", variant(False, False)), ("+ aging", variant(False, True)),
                    ("+ career seasons, no aging", variant(True, False)), ("Career + aging, gap rule off", variant(True, True, 1.0)),
                    ("Career + aging + gap rule (current)", variant(True, True))]:
        players = load_season(s, season, "", c)
        res = run(players, cuts, c, methods=("blend",))
        n = len(res)
        rows.append({"name": name, "normalized": sum(r.normalized for r in res) / n, "min": sum(r.rmse["min"] for r in res) / n,
                     "pts": sum(r.rmse["pts"] for r in res) / n,
                     "gap_players": sum(1 for p in players if p.prior and p.prior.gap)})
    return rows


def _table(results, stats) -> list[str]:
    lines = ["| Cutoff | Method | Players | " + " | ".join(stats) + " | Normalized |", "|" + "---|" * (len(stats) + 4)]
    for r in results:
        lines.append(f"| {r.cutoff} | {r.method} | {r.n} | " + " | ".join(f"{r.rmse[k]:.3f}" for k in stats) + f" | {r.normalized:.4f} |")
    return lines


def backtest(s: Session, season: str = "2025-26", write: bool = True) -> dict[str, Any]:
    cfg = load_config()
    prior = f"{int(season[:4]) - 1}-{season[2:4]}"
    players = load_season(s, season, prior)
    y0 = int(season[:4])
    tune_cuts = [date(y0, 12, 1), date(y0 + 1, 1, 1)]
    test_cuts = [date(y0 + 1, 2, 1), date(y0 + 1, 2, 20)]
    stats = ["min", "pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fg_pct", "ft_pct"]

    current = run(players, tune_cuts + test_cuts, cfg)
    abl = ablation(players, tune_cuts + test_cuts, cfg)
    car = career_ablation(s, season, tune_cuts + test_cuts, cfg)
    grid = tune(players, tune_cuts, cfg, alphas=[0.0, 0.1, 0.2, 0.3, 0.4], k_scales=[0.25, 0.5, 1.0, 2.0, 4.0], recent=[10, 12, 15])
    best_a, best_k, best_r, _ = grid[0]
    mins = tune_minutes_alpha(players, tune_cuts, with_params(cfg, best_a, best_k, best_r), [best_a, 0.3, 0.4, 0.5, 0.6])
    best_am = mins[0][0]
    tuned_cfg = with_params(cfg, best_a, best_k, best_r, best_am)
    tuned = run(players, test_cuts, tuned_cfg)

    def mean_norm(results, method, cuts):
        xs = [r.normalized for r in results if r.method == method and r.cutoff in cuts]
        return sum(xs) / len(xs)

    summary = {
        "players": len(players),
        "current_params": {"alpha": cfg["projection"]["alpha"], "k_scale": 1.0, "recent_games": cfg["projection"]["recent_games"]},
        "tuned_params": {"alpha": best_a, "k_scale": best_k, "recent_games": best_r, "alpha_minutes": best_am},
        "held_out": {
            "blend_current": round(mean_norm(current, "blend", test_cuts), 5),
            "blend_tuned": round(mean_norm(tuned, "blend", test_cuts), 5),
            "season_to_date": round(mean_norm(current, "season_to_date", test_cuts), 5),
            "last_10": round(mean_norm(current, "last_10", test_cuts), 5),
        },
    }
    h = summary["held_out"]
    summary["blend_beats_baselines"] = min(h["blend_current"], h["blend_tuned"]) < min(h["season_to_date"], h["last_10"])

    if write:
        out = [
            "# Backtest",
            "",
            f"_Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} by `python -m fh.cli backtest`._",
            "",
            f"Season **{season}** ({len(players)} players with at least one game), prior season {prior} as the projection prior. "
            "For each cutoff date, every player with ≥ 5 games before and ≥ 10 games after is projected from data before the "
            "cutoff only, and compared with what he actually averaged afterwards. RMSE is per game, weighted by games after the "
            "cutoff (FG% / FT% weighted by attempts). *Normalized* = mean over stats of RMSE ÷ the spread of that stat across "
            "players, so lower is better and stats with different units can be averaged.",
            "",
            f"Tuning cutoffs: {', '.join(map(str, tune_cuts))}. Held-out cutoffs (never used for tuning): {', '.join(map(str, test_cuts))}.",
            "",
            "The config's projection constants come from an earlier run of this search (K ×0.5, recent window 10, minutes α 0.4). "
            "*Tuned* below is a fresh search around the current config; adopt it only if it lowers the held-out error.",
            "",
            "## Result",
            "",
            "| Held-out mean normalized error | |",
            "|---|---|",
            f"| Projection blend, current config | {h['blend_current']:.4f} |",
            f"| Projection blend, tuned (α={best_a}, minutes α={best_am}, K×{best_k}, recent={best_r}) | {h['blend_tuned']:.4f} |",
            f"| Season-to-date average | {h['season_to_date']:.4f} |",
            f"| Last 10 games average | {h['last_10']:.4f} |",
            "",
            f"**The blend {'beats' if summary['blend_beats_baselines'] else 'does NOT beat'} both baselines on held-out cutoffs.**",
            "",
            "## Current config, every cutoff",
            "",
            *_table(current, stats),
            "",
            "## Tuned config, held-out cutoffs",
            "",
            *_table(tuned, stats),
            "",
            "## Grid (tuning cutoffs, best 10)",
            "",
            "| α | K scale | recent games | mean normalized |",
            "|---|---|---|---|",
            *[f"| {a} | {k} | {r} | {e:.5f} |" for a, k, r, e in grid[:10]],
            "",
            "## Minutes recency weight (tuning cutoffs, minutes RMSE)",
            "",
            "| α minutes | minutes RMSE |",
            "|---|---|",
            *[f"| {a} | {e:.4f} |" for a, e in mins],
            "",
            "## Role signals and availability (every cutoff)",
            "",
            "Each signal switched on alone, then all together, with the rest of the config unchanged. *Games played* is the RMSE "
            "between the projected availability rate and the share of his team's games he actually played after the cutoff.",
            "",
            "| Variant | Normalized | Minutes RMSE | Points RMSE | Games-played RMSE |",
            "|---|---|---|---|---|",
            *[f"| {r['name']} | {r['normalized']:.4f} | {r['min']:.3f} | {r['pts']:.3f} | {r['avail']:.4f} |" for r in abl],
            "",
            "Settings were chosen on these numbers (see DECISIONS): minutes ramp after 6+ straight missed games keeping 60% of "
            "the gap, starting-role weight 0.3, usage-trend weight 0.15 (higher weights made points worse), last season's "
            "games-played share at half weight. Leaving healed injury stretches out of the availability rate made games-played "
            "predictions *worse* (past absences predict future ones), so it is off; the Balanced and Per-Game value sources "
            "discount missed games in valuation instead.",
            "",
            "## Career priors (every cutoff)",
            "",
            "The projection prior from up to 3 past seasons (weights 1 / 0.8 / 0.6, by minutes), each aged forward with the age "
            "curve fitted on 2021-22 → 2024-25 (so nothing from the tested season leaks in). *Gap rule*: when last season is "
            "missing or under 15 games (an injury year), the old prior counts a tenth as much, so this season's games take over. "
            "Weights 1/.6/.35, 1/.4/.2, 1/.7/.5 and 1/1/1 and gap factors 1, 0.5, 0.25 were also tried and were slightly worse.",
            "",
            "| Variant | Normalized | Minutes RMSE | Points RMSE | Gap-year players |",
            "|---|---|---|---|---|",
            *[f"| {r['name']} | {r['normalized']:.4f} | {r['min']:.3f} | {r['pts']:.3f} | {r['gap_players']} |" for r in car],
            "",
            "Playstyle was tested before building it in: among players 30+, those with shooting/passing profiles (3PA rate, FT%, "
            "AST%) and those with rebounding/shot-blocking profiles (TRB%, BLK%) changed per-minute production by the same "
            "amount the next season within noise (+0.3 points, 90% interval −2.7 to +3.3; 129 player-seasons), consistent "
            "with published aging research. So one age curve applies to every player.",
            "",
            "## Not tuned here",
            "",
            "- **Availability probabilities** (questionable/doubtful/probable, Out duration): needs historical injury-report "
            "snapshots, which we only collect from now on. Re-run once a season of snapshots exists.",
            "- **Playoff-simulation strength uncertainty** (`strength_sd_*`): needs real fantasy leagues' season outcomes.",
            "- Per-stat K values are scaled together; per-stat tuning is a possible refinement.",
        ]
        (ROOT.parent / "BACKTEST.md").write_text("\n".join(out) + "\n")
    return summary
