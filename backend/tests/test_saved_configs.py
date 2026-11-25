"""Saved scoring configurations, restored by an anonymous visitor cookie."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    from fh.api.main import app
    return TestClient(app)


CATS = {"scoring": "cats", "cats": ["tov", "pts", "reb", "made_up"], "weights": {}}
POINTS = {"scoring": "points", "cats": [], "weights": {"pts": 1, "reb": 1.2, "ast": 1.5, "stl": 3, "blk": 3, "tov": -1}}


def test_first_visit_issues_an_httponly_cookie_and_configs_survive_reconnect(client):
    r = client.get("/api/me/scoring-configs")
    assert r.json() == {"configs": [], "active_id": None}
    cookie = r.headers["set-cookie"]
    assert "fh_vid=" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")
    saved = client.post("/api/me/scoring-configs", json={"name": "Home league", "config": CATS}).json()
    assert saved["config"]["cats"] == ["pts", "reb", "tov"]  # canonical order; unknown category dropped
    # "Reconnect": a new client that sends the same cookie gets the configs back.
    from fh.api.main import app
    again = TestClient(app, cookies={"fh_vid": client.cookies["fh_vid"]}).get("/api/me/scoring-configs").json()
    assert [c["name"] for c in again["configs"]] == ["Home league"] and again["active_id"] == saved["id"]


def test_visitors_cannot_see_or_delete_each_others_configs(client):
    mine = client.post("/api/me/scoring-configs", json={"name": "Mine", "config": POINTS}).json()
    from fh.api.main import app
    stranger = TestClient(app)
    assert stranger.get("/api/me/scoring-configs").json()["configs"] == []
    assert stranger.delete(f"/api/me/scoring-configs/{mine['id']}").status_code == 404
    assert stranger.post(f"/api/me/scoring-configs/{mine['id']}/activate").status_code == 404


def test_saving_under_the_same_name_updates_and_validation(client):
    a = client.post("/api/me/scoring-configs", json={"name": "X", "config": CATS}).json()
    b = client.post("/api/me/scoring-configs", json={"name": "X", "config": POINTS}).json()
    assert a["id"] == b["id"] and b["config"]["scoring"] == "points"
    assert client.post("/api/me/scoring-configs", json={"name": "bad", "config": {"scoring": "cats", "cats": []}}).status_code == 422
    assert client.post("/api/me/scoring-configs", json={"name": "bad", "config": {"scoring": "points", "weights": {}}}).status_code == 422
    assert client.post("/api/me/scoring-configs", json={"name": "", "config": CATS}).status_code == 422
    assert client.delete(f"/api/me/scoring-configs/{a['id']}").status_code == 200
    assert client.get("/api/me/scoring-configs").json() == {"configs": [], "active_id": None}
