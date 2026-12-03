"""Waiver advice: pickups, streamers and drops come from the team model, and the signals are wired in."""

from fh.db import session_scope
from fh.ingest import waivers as wv

from .test_hypothetical_trade import _league


def test_waiver_report(db_url):
    with session_scope(db_url) as s:
        lg, m, a, _b, _c = _league(s)
        fa = m.free_agents()
        trending = fa[0].player_id
        r = wv.waiver_report(s, lg, a, own={trending: {"owned": 40.0, "change": 8.0, "started": 20.0}})
        assert r["week"] is not None and r["sentiment_available"]
        rows = r["pickups"] + r["streamers"]
        roster = {str(p) for p in m.rosters[a]}
        for x in rows:
            assert x["player_id"] not in roster and x["drop"]["player_id"] in roster
        hot = next((x for x in rows if x["player_id"] == str(trending)), None)
        if hot:
            assert any("Trending up" in why for why in hot["reasons"])
        for d in r["drops"]:
            assert d["player_id"] in roster and d["why"]
        # One free agent per drop, and one drop per free agent (D71).
        assert len({d["player_id"] for d in r["drops"]}) == len(r["drops"])
        assert len({d["replace_with"] for d in r["drops"]}) == len(r["drops"])
        # Pickups are ordered by score, streamers by this week's gain.
        assert [x["score"] for x in r["pickups"]] == sorted((x["score"] for x in r["pickups"]), reverse=True)
        assert [x["week_gain"] for x in r["streamers"]] == sorted((x["week_gain"] for x in r["streamers"]), reverse=True)


def test_ownership_parse():
    from fh.sources.espn_fantasy import fetch_ownership
    body = {"players": [{"player": {"id": 1, "ownership": {"percentOwned": 55.5, "percentChange": -2.0, "percentStarted": 30}}},
                        {"player": {"id": 2}}]}
    out = fetch_ownership(2027, fetch=lambda url, params, headers: (200, body))
    assert out == {"1": {"owned": 55.5, "change": -2.0, "started": 30.0, "positions": []}}
