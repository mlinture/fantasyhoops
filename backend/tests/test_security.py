"""D79: hosting safeguards. Leagues belong to the browser that imported them; public mode answers only the site's
proxy, rate-limits per client, and needs the site's header on writes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from fh.api.security import SlidingWindow, rate_limited
from fh.db import League, PlayerIdMap, session_scope


@pytest.fixture
def leagues(db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("FH_ADMIN_TOKEN", "a-long-enough-admin-key-for-tests")
    from fh.engine.league import LeagueSettings
    from fh.ingest.leagues import create_league
    from .test_phase3 import small_league_setup
    with session_scope(db_url) as s:
        small_league_setup(s)
        ids = [pid for (pid,) in s.execute(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))][:8]
        st = LeagueSettings(num_teams=2, roster_slots={"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 0, "IR": 1},
                            playoff_teams=1, regular_season_weeks=10)
        mine = create_league(s, "Mine", st, ["A", "B"], [ids[:4], ids[4:8]])
        mine.owner_visitor_id = "visitor-a"
        theirs = create_league(s, "Theirs", st, ["C", "D"], [[], []])
        theirs.owner_visitor_id = "visitor-b"
        legacy = create_league(s, "Legacy", st, ["E", "F"], [[], []])
        return {"mine": mine.league_id, "theirs": theirs.league_id, "legacy": legacy.league_id}


def client_as(vid: str | None) -> TestClient:
    from fh.api.main import app
    c = TestClient(app)
    if vid:
        c.cookies.set("fh_vid", vid)
    return c


def test_a_browser_sees_only_its_own_leagues(leagues):
    a = client_as("visitor-a")
    names = {lg["name"] for lg in a.get("/api/leagues").json()}
    assert names == {"Mine", "Legacy"}  # legacy (unowned) leagues show only when running locally
    theirs = leagues["theirs"]
    for path in (f"/api/leagues/{theirs}", f"/api/leagues/{theirs}/power-rankings", f"/api/leagues/{theirs}/activity",
                 f"/api/rankings?league_id={theirs}", f"/api/movers?league_id={theirs}"):
        assert a.get(path).status_code == 404, path
    assert a.post(f"/api/leagues/{theirs}/sync").status_code == 404
    assert a.delete(f"/api/leagues/{theirs}").status_code == 404
    assert a.post("/api/trades/evaluate", json={"league_id": theirs, "items": [{"from_team": 1, "to_team": 2, "player_id": 1}]}).status_code == 404
    assert a.get(f"/api/leagues/{leagues['mine']}").status_code == 200
    # No cookie: no leagues but the legacy one
    assert {lg["name"] for lg in client_as(None).get("/api/leagues").json()} == {"Legacy"}


def test_removing_a_league_deletes_it(leagues, db_url):
    a = client_as("visitor-a")
    assert a.delete(f"/api/leagues/{leagues['mine']}").status_code == 200
    with session_scope(db_url) as s:
        assert s.get(League, leagues["mine"]) is None


def test_trade_workflow_and_manual_leagues_are_not_served(leagues):
    a = client_as("visitor-a")
    assert a.post("/api/trades", json={}).status_code in (404, 405)
    assert a.post("/api/leagues", json={"name": "x", "team_names": ["a", "b"]}).status_code in (404, 405)
    assert a.get(f"/api/leagues/{leagues['mine']}/notifications?team_id=1").status_code == 404


def test_public_mode_needs_the_proxy_secret_and_the_site_header(leagues, monkeypatch):
    monkeypatch.setenv("FH_PUBLIC", "1")
    monkeypatch.setenv("FH_PROXY_SECRET", "proxy-secret-for-tests")
    c = client_as("visitor-a")
    assert c.get("/api/meta").status_code == 404
    assert c.get("/api/meta", headers={"x-fh-proxy-secret": "wrong"}).status_code == 404
    ok = {"x-fh-proxy-secret": "proxy-secret-for-tests", "x-fh-client-ip": "203.0.113.9"}
    r = c.get("/api/meta", headers=ok)
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    # Writes need the site's own header (another site can't set it without CORS, which isn't allowed)
    assert c.put("/api/me/prefs", json={"league_id": 1}, headers=ok).status_code == 403
    r = c.put("/api/me/prefs", json={"league_id": 1}, headers={**ok, "x-fh-client": "web"})
    assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()
    # Legacy leagues are hidden in public until the admin claims them by signing in
    assert {lg["name"] for lg in c.get("/api/leagues", headers=ok).json()} == {"Mine"}
    login = c.post("/api/admin/login", json={"token": "a-long-enough-admin-key-for-tests"}, headers={**ok, "x-fh-client": "web"})
    assert login.status_code == 200 and login.json()["claimed_leagues"] == 1
    assert {lg["name"] for lg in c.get("/api/leagues", headers=ok).json()} == {"Mine", "Legacy"}


def test_rate_limits_per_client_and_in_total():
    lim = SlidingWindow()
    rules = [("login", lambda m, p: p == "/login", 2, 60, 3)]
    assert rate_limited("POST", "/login", "1.1.1.1", rules, lim) is None
    assert rate_limited("POST", "/login", "1.1.1.1", rules, lim) is None
    assert rate_limited("POST", "/login", "1.1.1.1", rules, lim) == "login"  # per client
    assert rate_limited("POST", "/login", "2.2.2.2", rules, lim) is None
    assert rate_limited("POST", "/login", "3.3.3.3", rules, lim) == "login"  # all clients together
    assert rate_limited("GET", "/other", "1.1.1.1", rules, lim) is None
    # The window moves on
    assert lim.allow("k", 1, 10, now=0) and not lim.allow("k", 1, 10, now=5) and lim.allow("k", 1, 10, now=11)


def test_dev_stand_in_visitor_needs_public_mode_and_the_secret(leagues, monkeypatch):
    c = client_as(None)
    stand_in = {"x-fh-as-visitor": "visitor-a"}
    # Local (non-public) mode ignores it: no cookie, so only the legacy league
    assert {lg["name"] for lg in c.get("/api/leagues", headers=stand_in).json()} == {"Legacy"}
    monkeypatch.setenv("FH_PUBLIC", "1")
    monkeypatch.setenv("FH_PROXY_SECRET", "proxy-secret-for-tests")
    assert c.get("/api/leagues", headers=stand_in).status_code == 404  # no secret
    signed = {"x-fh-proxy-secret": "proxy-secret-for-tests", **stand_in}
    assert {lg["name"] for lg in c.get("/api/leagues", headers=signed).json()} == {"Mine"}


def test_hosted_proxy_never_forwards_the_stand_in_header():
    import re
    src = open(__file__.replace("backend/tests/test_security.py", "api/proxy.js")).read()
    allowed = re.search(r"PASS_REQUEST = \[([^\]]*)\]", src).group(1)
    assert "as-visitor" not in allowed and "x-fh-as-visitor" not in src
