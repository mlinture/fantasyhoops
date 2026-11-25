"""Risers and fallers: value now vs. a weekly checkpoint under the caller's scoring, with reasons; ESPN pickup limits."""

from __future__ import annotations

import json

from fh.sources.espn_fantasy import acquisition_rules, matchup_limit

from .test_explain_and_scoring import POINTS, client  # noqa: F401 - fixture


def test_movers_compare_with_checkpoint_under_same_settings(client):  # noqa: F811
    w = json.dumps(POINTS)
    d = client.get(f"/api/movers?format=redraft&scoring=points&weights={w}&weeks=2&limit=50&pool=600").json()
    assert d["available_weeks"], "the fixture's nightly recompute builds weekly checkpoints"
    assert d["weeks"] in d["available_weeks"]
    assert d["risers"] or d["fallers"]
    for side, sign in (("risers", 1), ("fallers", -1)):
        rows = d[side]
        assert all(sign * r["change"] > 0 for r in rows)
        assert all(abs(r["change"] - (r["value"] - r["value_then"])) < 0.11 for r in rows)
        assert [sign * r["change"] for r in rows] == sorted((sign * r["change"] for r in rows), reverse=True)
        assert all(r["reasons"] for r in rows)
    # Points: each driver is weight × change in the projected stat
    for r in d["risers"] + d["fallers"]:
        for x in r["drivers"]:
            assert x["unit"] == "FP"
    # "Now" matches the rankings under the same settings
    ranked = {p["player"]["id"]: p["value"] for p in client.get(f"/api/rankings?format=redraft&scoring=points&weights={w}").json()["players"]}
    for r in d["risers"][:3]:
        assert ranked[r["player"]["id"]] == r["value"]


def test_espn_pickup_limit_is_one_pool_per_matchup():
    # The synced league's raw settings: 1.0 per scoring period, pooled over the matchup (no daily cap).
    rules = acquisition_rules({"matchupAcquisitionLimit": 1.0, "matchupLimitPerScoringPeriod": True, "acquisitionLimit": -1})
    assert rules["per"] == "matchup" and rules["scales_with_days"]
    assert matchup_limit(rules, 7) == 7 and matchup_limit(rules, 6) == 6
    flat = acquisition_rules({"matchupAcquisitionLimit": 4, "matchupLimitPerScoringPeriod": False})
    assert matchup_limit(flat, 7) == 4 and matchup_limit(flat, 14) == 4
    assert matchup_limit(acquisition_rules({"matchupAcquisitionLimit": -1}), 7) is None


def test_unscheduled_games_are_estimated_in_the_empty_window(session):
    """80 of 82 games scheduled + an empty run of December days: each team's 2 missing games land in that run."""
    from datetime import date, timedelta
    from fh.db import NbaGame, NbaTeam
    from fh.ingest.schedule_fill import tbd_games
    teams = [f"T{i}" for i in range(4)]
    for t in teams:
        session.add(NbaTeam(nba_team_id=t, abbreviation=t, name=t))
    gid = 0
    d = date(2026, 10, 20)
    pairs = [(teams[0], teams[1]), (teams[2], teams[3])]
    n = 0
    while n < 80:  # 80 games each, skipping Dec 4–11 and Dec 24
        if not (date(2026, 12, 4) <= d <= date(2026, 12, 11) or d == date(2026, 12, 24)):
            for h, a in pairs:
                gid += 1
                session.add(NbaGame(game_id=gid, season="2026-27", game_date=d, home_team_id=h, away_team_id=a, status="scheduled"))
            n += 1
        d += timedelta(days=1)
    session.flush()
    est = tbd_games(session, "2026-27")
    assert len(est) == 8 and {t for _, t in est} == set(teams)
    assert all(date(2026, 12, 4) <= day <= date(2026, 12, 11) for day, _ in est)  # not Christmas Eve
    assert all(len({day for day, t in est if t == team}) == 2 for team in teams)  # two different days each
