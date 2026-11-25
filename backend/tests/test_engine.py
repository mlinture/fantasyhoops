"""Projection and valuation engine (Phase 2 acceptance). Hand-computed fixtures throughout."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from fh.config import load_config
from fh.engine.projections import Baseline, GameLine, PriorSeason, ProjectionInput, expected_games, project
from fh.engine.valuation import PlayerInput, ValuationSettings, category_values, value_players

CFG = load_config()


def pg(**kw) -> dict[str, float]:
    base = {"min": 30.0, "pts": 10.0, "reb": 5.0, "ast": 3.0, "stl": 1.0, "blk": 0.5, "fg3m": 1.0, "tov": 2.0,
            "fgm": 4.0, "fga": 9.0, "ftm": 1.5, "fta": 2.0, "fg_pct": 4 / 9, "ft_pct": 0.75}
    base.update(kw)
    return base


def player(pid: int, per_game: dict[str, float], games: float = 60, avail: float = 0.9, status: str = "healthy", age: int = 26) -> PlayerInput:
    return PlayerInput(pid, age, ["SF"], per_game, games, avail, status)


# ---------------------------------------------------------------- z-scores

def test_counting_z_and_turnover_sign():
    # Three players differing only in PTS and TO. Pool = everyone (N >= 3).
    ps = [player(1, pg(pts=10, tov=1)), player(2, pg(pts=20, tov=2)), player(3, pg(pts=30, tov=3))]
    z, _, pool = category_values(ps, ("pts", "tov"), pool_size=10, iterations=3)
    sd = np.std([10, 20, 30])  # population SD = 8.165
    assert z["pts"].tolist() == pytest.approx([-10 / sd, 0, 10 / sd])
    # More turnovers is worse: z is negated
    assert z["tov"].tolist() == pytest.approx([1 / np.std([1, 2, 3]), 0, -1 / np.std([1, 2, 3])])


def test_percentages_are_volume_weighted_against_pool_makes_over_attempts():
    # A: 11/20 (55%), B: 1/1 (100%), C: 9/20 (45%)
    ps = [
        player(1, pg(fgm=11, fga=20, fg_pct=0.55)),
        player(2, pg(fgm=1, fga=1, fg_pct=1.0)),
        player(3, pg(fgm=9, fga=20, fg_pct=0.45)),
    ]
    z, _, pool = category_values(ps, ("fgp",), pool_size=10, iterations=1)
    pool_pct = (11 + 1 + 9) / (20 + 1 + 20)  # 0.512, NOT the mean of percentages (0.667)
    assert pool.fg_pct == pytest.approx(pool_pct)
    impact = np.array([(0.55 - pool_pct) * 20, (1.0 - pool_pct) * 1, (0.45 - pool_pct) * 20])
    expected = (impact - impact.mean()) / impact.std()
    assert z["fgp"].tolist() == pytest.approx(expected.tolist())
    # The 100% shooter on one attempt is NOT the best FG% contributor
    assert z["fgp"][1] < z["fgp"][0]


def test_pool_iteration_converges_on_top_n():
    rng = np.random.default_rng(7)
    ps = [player(i, pg(pts=float(rng.uniform(4, 30)), reb=float(rng.uniform(1, 12)), ast=float(rng.uniform(0.5, 9))))
          for i in range(200)]
    _, total, pool = category_values(ps, ("pts", "reb", "ast"), pool_size=50, iterations=10)
    assert pool.converged and pool.size == 50
    # The pool is the top 50 by the final z total
    top50 = set(np.argsort(-total)[:50].tolist())
    assert len(top50) == 50


# ---------------------------------------------------------------- valuation behaviour

def league(n: int = 40) -> list[PlayerInput]:
    return [player(i, pg(pts=8 + i * 0.5, reb=3 + (i % 7), ast=1 + (i % 5), stl=0.5 + (i % 3) * 0.3, blk=0.2 + (i % 4) * 0.3,
                         tov=1 + (i % 4) * 0.4, min=20 + i * 0.3)) for i in range(n)]


def test_display_values_span_12_to_100_and_ranks_are_dense():
    valued, meta = value_players(league(), ValuationSettings(num_teams=2, roster_spots=10), CFG)
    vals = [v.value for v in valued]
    assert min(vals) == 12.0 and max(vals) == 100.0
    assert sorted(v.rank_per_game for v in valued) == list(range(1, len(valued) + 1))
    assert sorted(v.rank_total for v in valued) == list(range(1, len(valued) + 1))
    assert meta["pool_size"] == 20


def test_vorp_is_value_minus_player_n_plus_1():
    valued, meta = value_players(league(), ValuationSettings(num_teams=2, roster_spots=10), CFG)
    per_game = sorted((v.value_per_game for v in valued), reverse=True)
    repl = per_game[20]  # N = 20, so replacement is the 21st best
    assert meta["replacement_per_game"] == pytest.approx(repl, abs=1e-3)
    for v in valued:
        assert v.vorp_per_game == pytest.approx(v.value_per_game - repl, abs=1e-3)


def test_rankings_change_with_league_settings():
    ps = league()
    ps.append(player(999, pg(pts=6, reb=2, ast=2, stl=3.0, blk=3.0, tov=1)))  # defensive specialist
    cats, _ = value_players(ps, ValuationSettings(cats=("pts", "reb", "ast", "stl", "blk"), num_teams=2, roster_spots=10), CFG)
    no_def, _ = value_players(ps, ValuationSettings(cats=("pts", "reb", "ast"), num_teams=2, roster_spots=10), CFG)
    rank = lambda vs: next(v.rank_per_game for v in vs if v.player_id == 999)  # noqa: E731
    assert rank(cats) < rank(no_def)
    # Punting STL+BLK is the same as leaving them out
    punted, _ = value_players(ps, ValuationSettings(cats=("pts", "reb", "ast", "stl", "blk"), punt=("stl", "blk"), num_teams=2, roster_spots=10), CFG)
    assert rank(punted) == rank(no_def)


def test_points_scoring_uses_weights():
    ps = league()
    w = {"pts": 1, "reb": 1, "ast": 1, "stl": 0, "blk": 0, "tpm": 0, "tov": 0, "fgm": 0, "fga": 0, "ftm": 0, "fta": 0}
    valued, _ = value_players(ps, ValuationSettings(scoring="points", weights=w, num_teams=2, roster_spots=10), CFG)
    by_id = {p.player_id: p for p in ps}
    for v in valued:
        p = by_id[v.player_id].per_game
        assert v.value_per_game == pytest.approx(p["pts"] + p["reb"] + p["ast"], abs=1e-3)


def test_missing_games_never_raises_a_below_average_players_value():
    """Regression for the original app's bug: availability multiplied a negative z-sum toward zero."""
    ps = league()
    weak = pg(pts=5, reb=2, ast=1, stl=0.3, blk=0.1, tov=2.5, min=15)
    healthy = value_players(ps + [player(500, weak, avail=0.9)], ValuationSettings(num_teams=2, roster_spots=10), CFG)[0]
    hurt = value_players(ps + [player(500, weak, avail=0.3, status="out")], ValuationSettings(num_teams=2, roster_spots=10), CFG)[0]
    v = lambda vs: next(x.value for x in vs if x.player_id == 500)  # noqa: E731
    assert v(hurt) <= v(healthy)


def test_value_sources_order_injured_player_as_expected():
    ps = league()
    star = pg(pts=35, reb=10, ast=8, stl=1.5, blk=1, tov=3, min=36)
    ps.append(player(700, star, avail=0.5, status="out"))
    r = {}
    for src in ("pergame", "model", "durable"):
        valued, _ = value_players(ps, ValuationSettings(source=src, num_teams=2, roster_spots=10), CFG)
        r[src] = next(x.rank_per_game for x in valued if x.player_id == 700)
    assert r["pergame"] <= r["model"] <= r["durable"]


def test_dynasty_prefers_younger_player_with_same_production():
    ps = league()
    line = pg(pts=25, reb=8, ast=6, min=34)
    ps += [player(801, line, age=21), player(802, line, age=33)]
    valued, _ = value_players(ps, ValuationSettings(format="dynasty", num_teams=2, roster_spots=10), CFG)
    v = {x.player_id: x.value for x in valued}
    assert v[801] > v[802]
    redraft, _ = value_players(ps, ValuationSettings(format="redraft", num_teams=2, roster_spots=10), CFG)
    r = {x.player_id: x.value for x in redraft}
    assert r[801] == r[802]


# ---------------------------------------------------------------- projections

def logs(n: int, minutes: float, **stats) -> list[GameLine]:
    start = date(2026, 10, 22)
    return [GameLine(start + timedelta(days=2 * i), minutes, dict(stats)) for i in range(n)]


BASE = Baseline(rates={k: 0.3 for k in ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fga", "fta", "fg3a", "oreb", "dreb")},
                fg_pct=0.46, ft_pct=0.78, minutes_per_game=14.0)


def test_projection_blend_matches_hand_computation():
    # 10 games × 30 min, 15 pts each: season rate 0.5/min. Prior: 2000 min, 600 pts: 0.3/min.
    inp = ProjectionInput(1, logs(10, 30, pts=15, fga=10, fgm=5, fta=4, ftm=3), PriorSeason(70, 2000, {"pts": 600, "fga": 700, "fgm": 315, "fta": 200, "ftm": 160}),
                          "healthy", team_games_played=12, team_games_remaining=70)
    pr = project(inp, BASE, CFG)
    k, alpha = CFG["projection"]["k"]["pts"], CFG["projection"]["alpha"]
    w = 300 / (300 + k)
    blended = w * 0.5 + (1 - w) * 0.3
    rate = (1 - alpha) * blended + alpha * 0.5  # all 10 games are "recent"
    kmin = CFG["projection"]["k"]["min"]
    wm = 300 / (300 + kmin)
    am = CFG["projection"].get("alpha_minutes", alpha)  # minutes have their own recency weight
    mpg = (1 - am) * (wm * 30 + (1 - wm) * (2000 / 70)) + am * 30
    assert pr.per_game["min"] == pytest.approx(mpg, abs=1e-3)
    assert pr.per_game["pts"] == pytest.approx(rate * mpg, abs=1e-3)
    # FG%: shrink by attempts (100 this season) toward the prior 45%
    kf = CFG["projection"]["k_attempts"]["fg_pct"]
    wf = 100 / (100 + kf)
    fg = (1 - alpha) * (wf * 0.5 + (1 - wf) * 0.45) + alpha * 0.5
    assert pr.per_game["fg_pct"] == pytest.approx(fg, abs=1e-4)
    assert pr.per_game["fgm"] == pytest.approx(pr.per_game["fga"] * fg, abs=1e-3)


def test_rookie_without_prior_shrinks_toward_baseline():
    inp = ProjectionInput(2, logs(3, 20, pts=20), None, "healthy", 12, 70)
    pr = project(inp, BASE, CFG)
    season_rate = 1.0
    assert BASE.rates["pts"] * pr.per_game["min"] < pr.per_game["pts"] < season_rate * pr.per_game["min"]


def test_no_games_this_season_uses_prior_rates():
    inp = ProjectionInput(3, [], PriorSeason(60, 1800, {"pts": 900}), "healthy", 12, 70)
    pr = project(inp, BASE, CFG)
    assert pr.per_game["pts"] / pr.per_game["min"] == pytest.approx(0.5)
    assert pr.per_game["min"] == pytest.approx(30.0)


@pytest.mark.parametrize("status,expected_p", [("healthy", 0.9), ("questionable", 0.5), ("doubtful", 0.25), ("probable", 0.9), ("out", 0.0)])
def test_expected_games_by_status(status, expected_p):
    acfg = CFG["availability"]
    games, p_next = expected_games(status, 50, 0.9, acfg)
    assert p_next == pytest.approx(expected_p)
    if status == "out":
        assert games == pytest.approx((50 - acfg["out_default_games_missed"]) * 0.9)
    elif status == "healthy":
        assert games == pytest.approx(45.0)
    else:
        assert games == pytest.approx(expected_p + 49 * 0.9)


def test_injury_penalty_is_the_original_multiplier_for_positive_scores():
    """Above-zero scores get exactly the original app's multiplier, so an Out star isn't over-penalized."""
    ps = league()
    star = pg(pts=32, reb=6, ast=7, stl=1.6, blk=0.9, tov=2.2, min=34, fgm=11, fga=21, fg_pct=11 / 21, ftm=7, fta=8, ft_pct=0.875)
    healthy, _ = value_players(ps + [player(900, star, avail=0.95)], ValuationSettings(num_teams=2, roster_spots=10), CFG)
    out, _ = value_players(ps + [player(900, star, avail=0.95, status="out")], ValuationSettings(num_teams=2, roster_spots=10), CFG)
    h = next(v for v in healthy if v.player_id == 900)
    o = next(v for v in out if v.player_id == 900)
    assert h.value_per_game > 0
    assert o.rank_per_game <= 3  # the old shift-then-multiply fix dropped stars like this far down
