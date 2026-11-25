"""Phase 3: league settings, lineup optimizer, team model, all-play, power rankings, playoff simulation."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
from sqlalchemy import func, select

from fh.config import load_config
from fh.db import Matchup, RosterEntry, TeamStrength
from fh.engine.league import LeagueSettings, round_robin, season_weeks, week_of
from fh.engine.lineup import LineupPlayer, optimize_day, optimize_week
from fh.engine.simulation import simulate_season
from fh.engine.team_strength import (
    TeamWeek, all_play, compare, matchup_odds, p_beats, poisson_binomial, power_scores, project_team_week,
)

ELIG = load_config()["lineup"]["eligibility"]
DAY = date(2026, 11, 23)


def lp(pid, pos, value, team="DEN", p=1.0, ir=False):
    return LineupPlayer(pid, pos, team, value, p_default=p, on_ir=ir)


# ---------------------------------------------------------------- lineup optimizer

def test_position_eligibility_is_respected():
    slots = {"PG": 1, "C": 1}
    lineup = optimize_day([lp(1, ["C"], 10), lp(2, ["C"], 9)], DAY, slots, ELIG)
    assert lineup == {1: "C"}  # a center can never fill PG, even if it leaves PG empty


def test_flex_slots_accept_only_their_positions():
    slots = {"G": 1, "F": 1, "UTIL": 1}
    lineup = optimize_day([lp(1, ["PG"], 5), lp(2, ["C"], 9), lp(3, ["SF"], 4)], DAY, slots, ELIG)
    assert lineup[1] == "G" and lineup[3] == "F" and lineup[2] == "UTIL"


def test_optimal_assignment_beats_greedy():
    # Greedy would give the best player (PG/SG) the PG slot and leave SG unfillable; optimal fills both.
    slots = {"PG": 1, "SG": 1}
    lineup = optimize_day([lp(1, ["PG", "SG"], 10), lp(2, ["PG"], 8)], DAY, slots, ELIG)
    assert lineup == {1: "SG", 2: "PG"}


def test_higher_value_starts_when_slots_are_scarce():
    lineup = optimize_day([lp(1, ["SF"], 3), lp(2, ["SF"], 7), lp(3, ["SF"], 5)], DAY, {"SF": 1, "UTIL": 1}, ELIG)
    assert set(lineup) == {2, 3}


def test_ir_no_game_and_out_players_never_start():
    days = [DAY, DAY + timedelta(days=1)]
    roster = [lp(1, ["PG"], 10, ir=True), lp(2, ["PG"], 9, team="LAL"), lp(3, ["PG"], 8, p=0.0), lp(4, ["PG"], 1)]
    week = optimize_week(roster, days, {DAY: {"DEN"}, days[1]: {"DEN"}}, {"PG": 1, "UTIL": 1}, ELIG)
    assert week.starts[1] == 0 and week.starts[2] == 0 and week.starts[3] == 0
    assert week.starts[4] == 2
    assert week.scheduled[2] == 0 and week.scheduled[4] == 2


def test_questionable_player_counts_as_expected_starts():
    p = lp(1, ["C"], 10)
    p.p_by_day[DAY] = 0.5
    week = optimize_week([p], [DAY], {DAY: {"DEN"}}, {"C": 1}, ELIG)
    assert week.starts[1] == pytest.approx(0.5)


def test_weekly_games_limit():
    days = [DAY + timedelta(days=i) for i in range(4)]
    roster = [lp(i, ["SF"], 10 - i) for i in range(3)]
    week = optimize_week(roster, days, {d: {"DEN"} for d in days}, {"SF": 1, "UTIL": 2}, ELIG, weekly_games_limit=7)
    assert sum(week.starts.values()) == pytest.approx(7)
    # Days 1–2 start all three (6 games); on day 3 only one start is left and it goes to the best player.
    assert (week.starts[0], week.starts[1], week.starts[2]) == (3, 2, 2)
    assert week.daily[days[3]] == {}


# ---------------------------------------------------------------- calendar & schedule

def test_season_weeks_monday_to_sunday():
    weeks = season_weeks(date(2026, 10, 20), date(2027, 4, 11))  # Tue opener, Sun finale
    assert weeks[0].start == date(2026, 10, 20) and weeks[0].end == date(2026, 10, 25)
    assert all(w.start.weekday() == 0 and w.end.weekday() == 6 for w in weeks[1:])
    assert all(b.start == a.end + timedelta(days=1) for a, b in zip(weeks, weeks[1:]))
    assert week_of(date(2026, 11, 23), weeks).number == 6


@pytest.mark.parametrize("n", [4, 7, 12])
def test_round_robin_everyone_plays_everyone_once_per_cycle(n):
    teams = list(range(1, n + 1))
    cycle = round_robin(teams, n - 1 if n % 2 == 0 else n)
    pairs = [frozenset(p) for wk in cycle for p in wk]
    assert len(pairs) == len(set(pairs)) == n * (n - 1) // 2
    for wk in cycle:
        played = [t for p in wk for t in p]
        assert len(played) == len(set(played))  # nobody twice in a week


def test_settings_validation():
    assert LeagueSettings().validate() == []
    bad = LeagueSettings(num_teams=1, scoring_type="points", points_weights={}, playoff_teams=3)
    errs = " ".join(bad.validate())
    assert "num_teams" in errs and "points weight" in errs and "playoff_teams" in errs


# ---------------------------------------------------------------- probabilities

def tw(**mean) -> TeamWeek:
    return TeamWeek(mean, {k: (abs(v) * 0.1) ** 2 + 1e-6 for k, v in mean.items()})


def test_p_beats_is_complementary_and_turnovers_are_reversed():
    a, b = tw(pts=500, tov=60), tw(pts=480, tov=70)
    for c in ("pts", "tov"):
        assert p_beats(a, b, c) + p_beats(b, a, c) == pytest.approx(1.0)
    assert p_beats(a, b, "pts") > 0.5 and p_beats(a, b, "tov") > 0.5  # fewer turnovers wins


def test_poisson_binomial_is_a_distribution():
    ps = [0.1, 0.5, 0.9, 0.3, 0.7]
    d = poisson_binomial(ps)
    assert d.sum() == pytest.approx(1.0)
    assert float((np.arange(len(d)) * d).sum()) == pytest.approx(sum(ps))


def test_matchup_odds_sum_correctly():
    cats = ["pts", "reb", "ast", "tov"]
    a, b = tw(pts=500, reb=200, ast=110, tov=60), tw(pts=520, reb=190, ast=100, tov=65)
    ab, ba = matchup_odds(a, b, "categories_h2h", cats), matchup_odds(b, a, "categories_h2h", cats)
    assert ab.exp_cat_wins + ba.exp_cat_wins == pytest.approx(len(cats))
    assert ab.p_win + ba.p_win == pytest.approx(1.0)


def test_team_week_sums_starts_and_uses_makes_over_attempts():
    per_game = {1: {"pts": 20, "fgm": 8, "fga": 16, "ftm": 3, "fta": 4, "tov": 2},
                2: {"pts": 10, "fgm": 4, "fga": 10, "ftm": 1, "fta": 2, "tov": 1}}
    week = project_team_week({1: 3, 2: 2}, per_game, {1: {"pts": 5}, 2: {"pts": 3}}, ["pts", "fgp", "tov"], None)
    assert week.mean["pts"] == pytest.approx(80)
    assert week.mean["fgp"] == pytest.approx((24 + 8) / (48 + 20))
    assert week.var["pts"] == pytest.approx(3 * 25 + 2 * 9)


def test_all_play_wins_equal_losses():
    scores = {1: {"pts": 500, "tov": 60}, 2: {"pts": 480, "tov": 50}, 3: {"pts": 450, "tov": 70}}
    ap = all_play(scores, "categories_h2h", ["pts", "tov"])
    assert sum(r["w"] for r in ap.values()) == sum(r["l"] for r in ap.values())
    assert ap[1] == {"w": 3, "l": 1, "t": 0}
    assert compare(scores[1], scores[2], "categories_h2h", ["pts", "tov"], each_category=False) == {"a": 0, "b": 0, "t": 1}


def test_power_score_uses_projection_only_before_any_games():
    rec = {1: {"w": 0, "l": 0, "t": 0}, 2: {"w": 0, "l": 0, "t": 0}}
    out = power_scores(rec, rec, {1: 0.7, 2: 0.3}, load_config()["power_rankings"], 0, 20)
    assert out[1]["w_projected"] == pytest.approx(1.0) and out[1]["score"] == pytest.approx(0.7)


# ---------------------------------------------------------------- Monte Carlo

def league_inputs(n=8, weeks=6):
    teams = list(range(1, n + 1))
    cats = ["pts", "reb", "tov"]
    sched = round_robin(teams, weeks)
    weekly = [{t: tw(pts=480 + 6 * t, reb=190 + t, tov=60 - 0.5 * t) for t in teams} for _ in range(weeks)]
    records = {t: {"w": t, "l": 10 - t, "t": 0} for t in teams}
    return teams, cats, sched, weekly, records


@pytest.mark.parametrize("scoring,each", [("categories_h2h", True), ("categories_h2h", False)])
def test_playoff_odds_sum_to_playoff_slots_and_seeds_are_distributions(scoring, each):
    teams, cats, sched, weekly, records = league_inputs()
    res = simulate_season(teams, records, sched, weekly, scoring, cats, each, 4, sims=4000, seed=7,
                          strength_sd={"share": 0.05, "pct": 0.01, "ratio": 0.05})
    assert sum(res.playoff_pct.values()) == pytest.approx(4, abs=0.005 * 4)
    for t in teams:
        assert sum(res.seed_dist[t]) == pytest.approx(1.0, abs=1e-3)
    for place in range(len(teams)):
        assert sum(res.seed_dist[t][place] for t in teams) == pytest.approx(1.0, abs=1e-3)
    assert sum(res.exp_seed.values()) == pytest.approx(sum(range(1, len(teams) + 1)))
    # Stronger teams (higher id) make the playoffs more often
    assert res.playoff_pct[8] > res.playoff_pct[1]


def test_simulation_is_reproducible_with_a_fixed_seed():
    teams, cats, sched, weekly, records = league_inputs()
    a = simulate_season(teams, records, sched, weekly, "categories_h2h", cats, True, 4, 2000, seed=11)
    b = simulate_season(teams, records, sched, weekly, "categories_h2h", cats, True, 4, 2000, seed=11)
    c = simulate_season(teams, records, sched, weekly, "categories_h2h", cats, True, 4, 2000, seed=12)
    assert a.playoff_pct == b.playoff_pct and a.exp_seed == b.exp_seed
    assert a.playoff_pct != c.playoff_pct


def test_points_league_simulation():
    teams = [1, 2, 3, 4]
    sched = round_robin(teams, 3)
    weekly = [{t: TeamWeek({"fpts": 1000 + 50 * t}, {"fpts": 80.0 ** 2}) for t in teams} for _ in range(3)]
    res = simulate_season(teams, {t: {"w": 0, "l": 0, "t": 0} for t in teams}, sched, weekly, "points", [], False, 2, 3000, 3)
    assert sum(res.playoff_pct.values()) == pytest.approx(2, abs=0.01)
    assert res.exp_final_wins[4] > res.exp_final_wins[1]


# ---------------------------------------------------------------- leagues in the database

def small_league_setup(session):
    from fh.ingest import jobs
    from fh.ingest.recompute import nightly_recompute
    from fh.sources.bbref import BBRefHistorical
    from .conftest import FIX, no_network
    from .test_jobs import FixtureEspn
    espn = FixtureEspn()
    jobs.sync_players_rosters(session, espn)
    jobs.sync_schedule(session, espn, "2026-27")
    jobs.bbref_backfill(session, BBRefHistorical(no_network, FIX / "bbref"), "2025-26")
    jobs.finalize_games(session, espn)
    nightly_recompute(session, today=date(2026, 11, 23))


def test_league_lifecycle_in_db(session):
    from fh.db import Player, PlayerIdMap
    from fh.ingest.leagues import add_player, compute_team_strength, create_league, drop_player
    small_league_setup(session)
    den = [pid for (pid,) in session.execute(
        select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))][:8]
    settings = LeagueSettings(num_teams=2, roster_slots={"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 0, "IR": 1},
                              playoff_teams=1, regular_season_weeks=10)
    lg = create_league(session, "Test", settings, ["A", "B"], [den[:4], den[4:8]])
    assert session.scalar(select(func.count(Matchup.id)).where(Matchup.league_id == lg.league_id)) == 10
    from fh.db import FantasyTeam
    a, b = session.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id).order_by(FantasyTeam.fantasy_team_id))
    with pytest.raises(ValueError, match="already on team"):
        add_player(session, lg, b, den[0])
    with pytest.raises(ValueError, match="roster is full"):
        other = session.scalar(select(Player.player_id).where(Player.player_id.notin_(den)))
        add_player(session, lg, a, other)
    drop_player(session, a, den[3])
    assert session.get(RosterEntry, (a.fantasy_team_id, den[3])) is None

    out = compute_team_strength(session, lg, date(2026, 11, 23), sims=1000)
    rows = session.scalars(select(TeamStrength).where(TeamStrength.league_id == lg.league_id)).all()
    assert len(rows) == 2 and out["completed_weeks"] >= 1
    assert sum(r.playoff_pct for r in rows) == pytest.approx(1.0, abs=0.005)
    assert sorted(r.power_rank for r in rows) == [1, 2]
    # Completed weeks were scored from real box scores
    m = session.scalar(select(Matchup).where(Matchup.league_id == lg.league_id, Matchup.week == 1))
    assert m.result is not None and m.result["a_wins"] + m.result["b_wins"] + m.result["ties"] == 9


def test_out_player_returns_after_the_injury_window_in_later_weeks():
    """Regression: the Out window was counted from each projected week's start, so Out meant out forever."""
    from fh.engine.league import Week
    from fh.engine.model import LeagueModel, PlayerModel, project_week
    cfg = load_config()
    start = date(2026, 11, 23)
    days = [start + timedelta(days=i) for i in range(28)]
    playing = {d: {"DEN"} for d in days[::2]}  # a game every other day: 14 games in 4 weeks
    weeks = [Week(i + 1, days[7 * i], days[7 * i + 6]) for i in range(4)]
    pg = {k: 1.0 for k in ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta")}
    p = PlayerModel(1, "Hurt Guy", ["C"], "DEN", 5.0, 80.0, {}, pg, {}, 1.0, "out")
    m = LeagueModel(LeagueSettings(num_teams=2, roster_slots={"C": 1, "BENCH": 0, "IR": 0}), [1, 2], {1: "A", 2: "B"},
                    {1: [1], 2: []}, {1: [], 2: []}, {}, {1: p}, weeks, playing, start, start, {}, {}, {}, {}, 0, {}, cfg)
    starts = [project_week(m, [1], w).detail["starts"][1] for w in weeks]
    missed = cfg["availability"]["out_default_games_missed"]
    assert sum(starts) == pytest.approx(14 - missed)
    assert starts[-1] > 0  # back by week 4
