"""Value breakdown matches the rankings; season averages are real; leagues keep their own scoring; sample leagues
are never served (D79)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from fh.db import League, PlayerIdMap, session_scope

POINTS = {"pts": 1, "reb": 1.2, "ast": 1.5, "stl": 3, "blk": 3, "tov": -1}


@pytest.fixture
def client(db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    from fh.engine.league import LeagueSettings
    from fh.ingest.leagues import create_league
    from .test_phase3 import small_league_setup
    with session_scope(db_url) as s:
        small_league_setup(s)
        ids = [pid for (pid,) in s.execute(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))][:8]
        settings = LeagueSettings(num_teams=2, roster_slots={"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 0, "IR": 1},
                                  playoff_teams=1, regular_season_weeks=10)
        sample = create_league(s, "Sample", settings, ["A", "B"], [ids[:4], ids[4:8]], is_sample=True)
        real = create_league(s, "Real", settings, ["C", "D"], [[], []])
        ids_ = {"sample": sample.league_id, "real": real.league_id}
    from fh.api.main import app
    c = TestClient(app)
    c.ids = ids_
    return c


def test_breakdown_reproduces_the_ranked_value(client):
    w = json.dumps(POINTS)
    for mode in ("per_game", "total"):
        ranked = client.get(f"/api/rankings?format=redraft&scoring=points&mode={mode}&weights={w}").json()["players"]
        top = ranked[0]
        b = client.get(f"/api/players/{top['player']['id']}/value-breakdown?format=redraft&scoring=points&mode={mode}&weights={w}").json()
        assert b["result"]["value"] == top["value"] and b["result"]["rank"] == 1
        # FP/G is the sum of stat × weight
        assert sum(p["points"] for p in b["score"]["parts"]) == pytest.approx(b["score"]["per_game_score"], abs=0.05)
        sc = b["total"]["scale"] if mode == "total" else b["per_game_scale"]
        expect = 12 + 88 * (sc["score"] - sc["pool_low"]) / (sc["pool_high"] - sc["pool_low"])
        assert expect == pytest.approx(b["result"]["value"], abs=0.06)


def test_rankings_carry_real_season_averages(client):
    w = json.dumps(POINTS)
    p = next(x for x in client.get(f"/api/rankings?scoring=points&weights={w}").json()["players"] if x["season"])
    s = p["season"]
    expect = s["pts"] * 1 + s["reb"] * 1.2 + s["ast"] * 1.5 + s["stl"] * 3 + s["blk"] * 3 - s["tov"]
    assert s["fpts"] == pytest.approx(expect, abs=0.3) and s["gp"] >= 1 and s["min"] > 0
    cats = client.get("/api/rankings?scoring=cats").json()["players"]
    assert any(x["season"] and "z" in x["season"] for x in cats)


def test_leagues_keep_their_own_scoring_and_sample_leagues_are_gone(client):
    q = f"scoring=points&weights={json.dumps(POINTS)}"
    real = client.get(f"/api/leagues/{client.ids['real']}?{q}").json()
    assert real["scoring_type"] == "categories_h2h" and real["follows_your_scoring"] is False
    assert client.get(f"/api/leagues/{client.ids['sample']}?{q}").status_code == 404
    assert client.get(f"/api/rankings?league_id={client.ids['sample']}").status_code == 404
    assert [lg["league_id"] for lg in client.get("/api/leagues").json()] == [client.ids["real"]]
