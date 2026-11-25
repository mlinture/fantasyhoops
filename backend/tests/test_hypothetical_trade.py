"""Trade calculator what-ifs: players not on the sending team are assumed onto it before judging."""

from sqlalchemy import select

from fh.db import PlayerIdMap, session_scope
from fh.engine.league import LeagueSettings
from fh.engine.trades import TradeItem
from fh.ingest import trades as wf
from fh.ingest.leagues import create_league, load_model
from fh.ingest.recompute import eastern_today

from .test_phase3 import small_league_setup


def _league(s):
    small_league_setup(s)
    ids = [pid for (pid,) in s.execute(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))]
    settings = LeagueSettings(num_teams=3, roster_slots={"G": 1, "F": 1, "UTIL": 1, "BENCH": 0, "IR": 1},
                              playoff_teams=2, regular_season_weeks=10)
    lg = create_league(s, "L", settings, ["A", "B", "C"], [ids[0:3], ids[3:6], ids[6:9]])
    m = load_model(s, lg, eastern_today(), finalize=False)
    a, b, c = m.team_ids
    return lg, m, a, b, c


def test_player_from_a_third_team(db_url):
    with session_scope(db_url) as s:
        lg, m, a, b, c = _league(s)
        outsider = m.rosters[c][0]
        items = [TradeItem(a, b, outsider), TradeItem(b, a, m.rosters[b][0])]
        assert not wf.evaluate(s, lg, items, sims=0)["valid"]
        what_if = wf.evaluate(s, lg, items, sims=0, hypothetical=True)
        assert what_if["valid"], what_if.get("errors")
        assert what_if["hypothetical"] == [{"player_id": str(outsider), "name": m.players[outsider].name, "assumed_on": a, "really_on": c}]


def test_free_agent_and_original_untouched(db_url):
    with session_scope(db_url) as s:
        lg, m, a, b, _c = _league(s)
        fa = m.free_agents()[0].player_id
        m2, assumed = wf.assume_ownership(m, [TradeItem(a, b, fa)])
        assert fa in m2.rosters[a] and assumed[0]["really_on"] is None
        assert fa not in m.rosters[a]
        # Players already on the sending team are left alone.
        m3, none = wf.assume_ownership(m, [TradeItem(a, b, m.rosters[a][0])])
        assert m3 is m and none == []


def test_balance_suggestions_shrink_the_gap(db_url):
    with session_scope(db_url) as s:
        lg, m, a, b, _c = _league(s)
        best_b = max(m.rosters[b], key=lambda p: m.players[p].lineup_value)
        worst_a = min(m.rosters[a], key=lambda p: m.players[p].lineup_value)
        items = [TradeItem(a, b, worst_a), TradeItem(b, a, best_b)]
        out = wf.balance(s, lg, items)
        ev = wf.evaluate(s, lg, items, sims=0)
        assert out["gap"] is not None
        for sg in out["suggestions"]:
            assert abs(sg["gap_after"]) < abs(out["gap"])
            assert sg["from_team"] == (a if out["gap"] > 0 else b)
        assert ev["valid"]


def test_past_trade_verdict_is_the_engine_verdict(db_url, monkeypatch):
    """A completed trade's 'who is winning' = what undoing it today would cost each team, by the trade engine.
    (Streaming off: this tiny 3-player league is about the verdict plumbing; streaming has its own tests.)"""
    import fh.engine.trades as et
    monkeypatch.setattr(et, "streaming_enabled", lambda m: False)
    from datetime import datetime, timezone
    from types import SimpleNamespace
    with session_scope(db_url) as s:
        lg, m, a, b, _c = _league(s)
        # The trade already happened: a's best player is now on b, b's worst is now on a.
        best_a = max(m.rosters[a], key=lambda p: m.players[p].lineup_value)
        worst_b = min(m.rosters[b], key=lambda p: m.players[p].lineup_value)
        from fh.db import RosterEntry
        from sqlalchemy import select as sel
        for pid, new in ((best_a, b), (worst_b, a)):
            e = s.scalar(sel(RosterEntry).where(RosterEntry.league_id == lg.league_id, RosterEntry.player_id == pid))
            e.fantasy_team_id = new
        s.flush()
        row = SimpleNamespace(external_id="t1", happened_at=datetime(2026, 11, 1, tzinfo=timezone.utc), items=[
            {"player_id": best_a, "from_team": a, "to_team": b}, {"player_id": worst_b, "from_team": b, "to_team": a}])
        v = wf.past_trade_verdicts(s, lg, [row])["t1"]
        assert v["winner"] == b and v["gains"][str(b)] > v["gains"][str(a)]
        assert v["label"].endswith("is winning")
