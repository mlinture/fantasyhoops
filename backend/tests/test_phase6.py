"""Phase 6: backtest machinery on synthetic players whose true per-minute rates are known."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from fh.config import load_config
from fh.engine.backtest import PlayerSeason, per_game, run, score, Sample, tune
from fh.engine.projections import GameLine, PriorSeason


def synthetic_season(n_players=120, games=60, seed=5) -> list[PlayerSeason]:
    """Each player has a true per-36 profile; game lines are noisy draws; last season's rate is close to the truth."""
    rng = random.Random(seed)
    out = []
    start = date(2025, 10, 21)
    for pid in range(n_players):
        true = {"pts": rng.uniform(5, 30), "reb": rng.uniform(2, 12), "ast": rng.uniform(1, 9), "stl": rng.uniform(0.4, 2),
                "blk": rng.uniform(0.2, 2.5), "fg3m": rng.uniform(0, 4), "tov": rng.uniform(0.8, 4)}
        mpg = rng.uniform(14, 36)
        logs = []
        for g in range(games):
            mins = max(4.0, rng.gauss(mpg, 5))
            st = {k: max(0.0, rng.gauss(v * mins / 36, 0.45 * v * mins / 36 + 0.3)) for k, v in true.items()}
            fga = max(1.0, rng.gauss(0.45 * st["pts"], 2))
            st.update(fga=fga, fgm=fga * rng.uniform(0.38, 0.58), fta=max(0.0, rng.gauss(0.2 * st["pts"], 1)))
            st["ftm"] = st["fta"] * 0.78
            logs.append(GameLine(start + timedelta(days=2 * g), mins, st))
        prior_min = mpg * 70
        prior = PriorSeason(70, prior_min, {k: v * prior_min / 36 * rng.uniform(0.9, 1.1) for k, v in true.items()} |
                            {"fga": 0.45 * true["pts"] * prior_min / 36, "fgm": 0.21 * true["pts"] * prior_min / 36,
                             "fta": 0.2 * true["pts"] * prior_min / 36, "ftm": 0.156 * true["pts"] * prior_min / 36})
        out.append(PlayerSeason(pid, logs, prior))
    return out


CUTS = [date(2025, 12, 1), date(2026, 1, 1)]


def test_blend_beats_both_baselines_when_rates_are_stable():
    res = run(synthetic_season(), CUTS, load_config())
    by = {}
    for r in res:
        by.setdefault(r.method, []).append(r.normalized)
    mean = {k: sum(v) / len(v) for k, v in by.items()}
    assert mean["blend"] < mean["season_to_date"] < mean["last_10"]


def test_score_is_zero_for_perfect_predictions_and_weights_by_games():
    act = {k: 1.0 for k in ("min", "pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fg_pct", "ft_pct")}
    perfect = [Sample(1, dict(act), dict(act), 10, {"fg_pct": 5, "ft_pct": 5}),
               Sample(2, {k: v * 2 for k, v in act.items()}, {k: v * 2 for k, v in act.items()}, 3, {"fg_pct": 5, "ft_pct": 5})]
    r = score("x", CUTS[0], perfect)
    assert all(v == pytest.approx(0) for v in r.rmse.values())
    off = [Sample(1, {**act, "pts": 3.0}, dict(act), 10, {"fg_pct": 1, "ft_pct": 1}),
           Sample(2, dict(act), dict(act), 30, {"fg_pct": 1, "ft_pct": 1})]
    assert score("x", CUTS[0], off).rmse["pts"] == pytest.approx((4 * 10 / 40) ** 0.5)


def test_per_game_uses_makes_over_attempts():
    logs = [GameLine(date(2025, 11, 1), 30, {"fgm": 2, "fga": 10}), GameLine(date(2025, 11, 3), 30, {"fgm": 8, "fga": 10})]
    assert per_game(logs)["fg_pct"] == pytest.approx(0.5)


def test_tuning_grid_is_sorted_best_first():
    grid = tune(synthetic_season(40, 40), CUTS[:1], load_config(), alphas=[0.0, 0.3], k_scales=[0.5, 2.0], recent=[10])
    assert len(grid) == 4 and [g[3] for g in grid] == sorted(g[3] for g in grid)


def test_source_registry_builds_configured_adapters_and_refuses_unknown_or_keyless():
    from fh.sources import registry
    from fh.sources.espn import EspnSource
    assert isinstance(registry.build("espn", lambda u, p: "{}"), EspnSource)
    with pytest.raises(registry.SourceNotConfigured):
        registry.build("sportradar", lambda u, p: "{}")
    registry.ADAPTERS["paid_demo"] = (EspnSource, "FH_TEST_MISSING_KEY")
    try:
        with pytest.raises(registry.SourceNotConfigured, match="FH_TEST_MISSING_KEY"):
            registry.build("paid_demo", lambda u, p: "{}")
    finally:
        del registry.ADAPTERS["paid_demo"]
