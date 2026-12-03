"""Role signals in projections (minutes ramp, starting role, usage trend), availability by value source."""

from datetime import date, timedelta

from fh.config import load_config
from fh.engine.projections import (
    Baseline, GameLine, PriorSeason, ProjectionInput, absence_streaks, adjust_minutes, project, usage_rate,
)
from fh.engine.valuation import PlayerInput, source_games

D0 = date(2026, 10, 20)
BASE = Baseline({k: 0.4 for k in ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fga", "fta", "fg3a", "oreb", "dreb")}, 0.46, 0.78, 20.0)


def line(day: int, minutes: float, starter: bool = True, fga: float = 10, team_poss: float = 100.0) -> GameLine:
    return GameLine(D0 + timedelta(days=day), minutes, {"pts": minutes * 0.6, "fga": fga, "fta": 2, "tov": 2, "fgm": fga * 0.45, "ftm": 1.6},
                    starter, team_poss, 240.0, "CHA")


def test_absence_streaks_and_usage():
    dates = [D0 + timedelta(days=i) for i in range(12)]
    logs = [line(i, 30) for i in (0, 1, 7, 8, 9)]
    assert absence_streaks(logs, dates) == [(dates[2], dates[6], 5), (dates[10], dates[11], 2)]
    u = usage_rate(logs)
    assert abs(u - (10 + 0.44 * 2 + 2) * 48 / (30 * 100)) < 1e-9  # (FGA+.44FTA+TOV)·(team min/5) / (min·team poss)


def test_minutes_ramp_after_absence():
    cfg = load_config()
    pc = cfg["projection"]
    dates = [D0 + timedelta(days=i) for i in range(19)]  # through his last game (a miss after it would stop the ramp)
    # Played 6 games at 32, missed 7, back for 6 games climbing 18 → 28.
    logs = [line(i, 32) for i in range(6)] + [line(13 + i, m) for i, m in enumerate((18, 20, 22, 24, 26, 28))]
    inp = ProjectionInput(1, logs, None, "healthy", 20, 60, team_dates=dates)
    mpg, info = adjust_minutes(logs, inp, 25.0, None, pc)
    assert info["ramp"]["missed"] == 7 and info["ramp"]["before"] == 32.0
    assert 26.0 < mpg < 32.0  # toward 32, keeping part of the gap from his last three (26)
    # Already past his old level and still rising: follow his current minutes.
    logs2 = [line(i, 20) for i in range(6)] + [line(13 + i, m) for i, m in enumerate((22, 24, 26, 28, 30, 32))]
    mpg2, info2 = adjust_minutes(logs2, ProjectionInput(1, logs2, None, "healthy", 20, 60, team_dates=dates), 24.0, None, pc)
    assert mpg2 == info2["ramp"]["last3"] == 30.0
    # No absence: unchanged.
    flat = [line(i, 30) for i in range(20)]
    assert adjust_minutes(flat, ProjectionInput(1, flat, None, "healthy", 20, 60, team_dates=dates), 30.0, None, pc)[0] == 30.0


def test_no_ramp_for_a_player_back_out_of_the_rotation():
    """D78: a fringe player misses 6 games, plays one big game, then sits again. That isn't a return from injury."""
    cfg = load_config()
    dates = [D0 + timedelta(days=i) for i in range(17)]
    logs = [line(i, m) for i, m in enumerate((14, 3, 2, 12, 2, 14, 2))] + [line(13, 22)]  # missed 7-12, then 14-16
    inp = ProjectionInput(1, logs, None, "healthy", 17, 60, team_dates=dates)
    mpg, info = adjust_minutes(logs, inp, 11.6, None, cfg["projection"])
    assert "ramp" not in info and mpg == 11.6
    # Same pattern but he kept playing after the big game: the ramp may apply.
    logs2 = logs + [line(14, 22), line(15, 23), line(16, 24)]
    _, info2 = adjust_minutes(logs2, ProjectionInput(1, logs2, None, "healthy", 17, 60, team_dates=dates), 11.6, None, cfg["projection"])
    assert "ramp" in info2


def test_new_starter_minutes_move_up():
    cfg = load_config()
    dates = [D0 + timedelta(days=i) for i in range(15)]
    logs = [line(i, 20, starter=False) for i in range(10)] + [line(10 + i, 34, starter=True) for i in range(5)]
    mpg, info = adjust_minutes(logs, ProjectionInput(1, logs, None, "healthy", 15, 60, team_dates=dates), 24.0, None, cfg["projection"])
    assert info["role"]["change"] == "promoted" and mpg > 24.0


def test_projection_detail_and_prior_weight():
    cfg = load_config()
    dates = [D0 + timedelta(days=i) for i in range(20)]
    logs = [line(i, 30) for i in range(10, 20)]
    prior = PriorSeason(games=41, minutes=41 * 30, totals={"pts": 41 * 18, "fga": 41 * 14, "fgm": 41 * 6, "fta": 82, "ftm": 66})
    pr = project(ProjectionInput(1, logs, prior, "healthy", 20, 60, team_dates=dates), BASE, cfg)
    assert "usage" in pr.detail and "minutes" in pr.detail
    w = cfg["availability"]["prior_weight"]
    expect = (10 + w * 41) / (20 + w * 82)
    assert abs(pr.availability_rate - max(cfg["availability"]["healthy_floor"], min(expect, cfg["availability"]["healthy_cap"]))) < 1e-3


def test_value_source_games():
    cfg = load_config()
    src = cfg["valuation"]["sources"]
    p = PlayerInput(player_id=1, age=25, positions=["PG"], per_game={}, expected_games=36.0, availability_rate=0.6, injury_status="healthy")
    possible = 36.0 / 0.6
    assert source_games(p, src["durable"]) == 36.0
    assert abs(source_games(p, src["pergame"]) - possible) < 1e-9
    assert abs(source_games(p, src["model"]) - possible * 0.8) < 1e-9  # Balanced: half the track-record penalty
