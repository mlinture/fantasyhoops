"""Phase 4: trade evaluation, flags, suggestions and the workflow (brief §7, acceptance criteria)."""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from fh.config import load_config
from fh.db import FantasyTeam, NbaGame, Notification, PlayerIdMap, RosterEntry, Trade, TradeAuditLog, session_scope
from fh.engine.league import LeagueSettings, Week
from fh.engine.model import LeagueModel, PlayerModel
from fh.engine.trades import TradeItem, apply_trade, baseline, evaluate_trade, suggest_trades

CFG = load_config()
START = date(2026, 11, 23)


# ---------------------------------------------------------------- a synthetic league (pure engine tests)

def pm(pid, pos, scale, team="DEN", status="healthy", **over):
    base = {"pts": 12, "reb": 5, "ast": 3, "stl": 1, "blk": 0.6, "fg3m": 1.5, "tov": 1.6, "fgm": 4.5, "fga": 10, "ftm": 2, "fta": 2.5}
    per_game = {k: v * scale for k, v in base.items()}
    per_game.update(over)
    sd = {k: 0.4 * v for k, v in per_game.items()}
    z = {"pts": scale - 1, "reb": scale - 1, "ast": scale - 1, "stl": scale - 1, "blk": scale - 1, "tpm": scale - 1,
         "fgp": 0.0, "ftp": 0.0, "tov": -(scale - 1)}
    return PlayerModel(pid, f"P{pid}", [pos], team, lineup_value=(scale - 1) * 7, value=12 + 40 * scale, z=z,
                       per_game=per_game, sd=sd, availability_rate=0.9, injury_status=status)


def league(roster_size=4, playoff_teams=2, punts=None) -> LeagueModel:
    days = [START + timedelta(days=i) for i in range(28)]
    playing = {d: {"DEN", "LAL"} for d in days[::2]}
    weeks = [Week(i + 1, days[7 * i], days[7 * i + 6]) for i in range(4)]
    settings = LeagueSettings(num_teams=4, roster_slots={"UTIL": 3, "BENCH": roster_size - 3, "IR": 0},
                              playoff_teams=playoff_teams, regular_season_weeks=4)
    players = {}
    rosters = {}
    pid = 1
    for t, scales in zip((1, 2, 3, 4), ([2.0, 1.0, 1.0, 0.8], [1.3, 1.3, 1.0, 0.8], [1.1, 1.1, 1.0, 0.9], [1.0, 1.0, 1.0, 0.9])):
        rosters[t] = []
        for sc in scales[:roster_size]:
            players[pid] = pm(pid, "SF", sc)
            rosters[t].append(pid)
            pid += 1
    for sc in (0.7, 0.6):  # free agents
        players[pid] = pm(pid, "SF", sc)
        pid += 1
    sched = {w: [(1, 2), (3, 4)] if w % 2 else [(1, 3), (2, 4)] for w in range(1, 5)}
    zero = {t: {"w": 0, "l": 0, "t": 0} for t in rosters}
    return LeagueModel(settings, [1, 2, 3, 4], {1: "Star", 2: "Depth", 3: "C", 4: "D"}, rosters, {t: [] for t in rosters},
                       punts or {}, players, weeks, playing, START, START, sched, zero, {t: dict(v) for t, v in zero.items()},
                       {t: 0.0 for t in rosters}, 0, {}, CFG)


def test_two_for_one_forces_a_drop_and_a_pickup():
    """Without streaming: the open spot goes to the best available player."""
    m = league()
    m.cfg = {**m.cfg, "trades": {**m.cfg["trades"], "streaming": {**m.cfg["trades"]["streaming"], "enabled": False}}}
    items = [TradeItem(1, 2, 1), TradeItem(2, 1, 5), TradeItem(2, 1, 6)]  # the 2.0 star for two 1.3s
    ch = apply_trade(m, items)
    assert len(ch[1].after) == 4 and ch[1].forced_drops  # Star team receives two: must drop one
    assert len(ch[2].after) == 4 and ch[2].pickups  # Depth team receives one: picks up the best free agent
    # The best available player is the one the Star team just had to drop (0.8): he's on waivers, and better
    # than the best existing free agent (0.7).
    assert ch[1].forced_drops == [4] and ch[2].pickups == [4]


def test_uneven_trade_opens_a_streaming_spot():
    """With streaming (the default): every open spot is a streamer that plays on as many game days as the league's
    pickup limit allows, at the level of the best free agents; several open spots share the limit."""
    from fh.engine.trades import stream_adds_per_week, streamer
    m = league()
    ch = apply_trade(m, [TradeItem(1, 2, 1), TradeItem(2, 1, 5), TradeItem(2, 1, 6)])
    # The open spot is filled by holding the best free agent (D51); streaming stand-ins are tested directly below.
    assert ch[2].pickups[0] == 17 and ch[1].forced_drops == [4]
    sid = streamer(m, 2, 0, ch[2].after, "a")
    assert sid < 0 and m.players[sid].name.startswith("Streaming spot")
    assert sid not in {p.player_id for p in m.free_agents()}  # never offered as a real free agent
    days = [d for d, teams in m.playing.items() if m.players[sid].nba_team in teams]
    assert days  # he plays on real game days
    # Pickup limits come from the league's rules: 1 a day = 7 a week; 2 a matchup = 2; none synced = the default.
    m.acquisition = {"limit": 1, "per": "matchup", "scales_with_days": True}
    assert stream_adds_per_week(m) == 7
    m.acquisition = {"limit": 2, "per": "matchup"}
    assert stream_adds_per_week(m) == 2
    m.acquisition = None
    assert stream_adds_per_week(m) == m.cfg["trades"]["streaming"]["default_adds_per_week"]
    # A second open spot only gets the game days the first leaves uncovered.
    m2 = league()
    m2.acquisition = {"limit": 2, "per": "matchup"}
    a, b = streamer(m2, 2, 0, m2.rosters[2], "a"), streamer(m2, 2, 1, m2.rosters[2], "a")
    da = sum(1 for t in m2.playing.values() if m2.players[a].nba_team in t)
    db = sum(1 for t in m2.playing.values() if m2.players[b].nba_team in t)
    assert da > 0 and db < da


def test_one_sided_trade_is_rejected():
    """Every team in a trade sends and receives at least one player: 1-for-0 is not a trade (2-for-1 is)."""
    from fh.engine.trades import validate_items
    m = league()
    errs = validate_items(m, [TradeItem(1, 2, 1)])
    assert any("receive at least one" in e for e in errs)
    ev = evaluate_trade(m, [TradeItem(1, 2, 1)], sims=0, seed=1)
    assert not ev.valid
    assert not validate_items(m, [TradeItem(1, 2, 1), TradeItem(2, 1, 5), TradeItem(2, 1, 6)])


def test_streaming_is_credited_before_and_after_the_trade():
    """The 'before' projection streams too (each team's weakest spot, when a streamer beats him), so opening a roster
    spot is only worth the pickups the team couldn't already use, not a free streamer."""
    from fh.engine.trades import baseline, streamed_roster
    m = league()
    base = baseline(m, 0, 0)
    assert base.rosters is not None and set(base.rosters) == set(m.rosters)
    for t, added in base.streams.items():
        assert all(sid < 0 for sid in added)
        assert len(base.rosters[t]) == m.settings.roster_size
    # An open spot is streamed first; a full roster only streams its weakest spot if that's worth it.
    r, added = streamed_roster(m, 2, m.rosters[2][:-1], "a")
    assert len(r) == m.settings.roster_size and added and added[0] == 17  # held the best free agent


def test_lopsided_two_for_one_is_not_fair_just_because_values_add_up():
    """Two mid players (1.3 each = 2.6 'value') for one star (2.0): summing values says the star side loses big.
    Rosters and lineups say otherwise: the star side must drop a player and only 3 can start."""
    m = league()
    ev = evaluate_trade(m, [TradeItem(1, 2, 1), TradeItem(2, 1, 5), TradeItem(2, 1, 6)], sims=500, seed=3)
    star_side, depth_side = ev.teams[1], ev.teams[2]
    naive_star_side = (1.3 + 1.3) - 2.0  # value-sum verdict: star side wins by 0.6
    assert naive_star_side > 0
    # The engine's verdict comes from projected outcomes, and the two sides are not mirror images of a value sum.
    assert star_side.delta != pytest.approx(-depth_side.delta, abs=1e-3)
    assert star_side.forced_drops and depth_side.pickups
    assert any("expected category wins" in line for line in ev.summary)


def test_punting_changes_a_teams_valuation():
    trade = [TradeItem(3, 4, 9), TradeItem(4, 3, 13)]
    m_plain = league()
    m_punt = league(punts={3: ["stl", "blk", "tov"]})
    m_plain.players[9].per_game.update(stl=3.0, blk=3.0, tov=0.5)  # team 3 sends a defensive specialist…
    m_punt.players[9].per_game.update(stl=3.0, blk=3.0, tov=0.5)
    plain = evaluate_trade(m_plain, trade, sims=0, seed=0).teams[3]
    punt = evaluate_trade(m_punt, trade, sims=0, seed=0).teams[3]
    assert punt.punts == ["stl", "blk", "tov"]
    assert punt.delta > plain.delta  # …which costs less when those categories are punted


def test_evaluation_validates_items():
    m = league()
    bad = evaluate_trade(m, [TradeItem(1, 2, 5)], sims=0, seed=0)  # player 5 is on team 2, not 1
    assert not bad.valid and bad.errors


def test_flags_are_advisory_and_triggered_by_value_gap():
    m = league()
    m.cfg = dict(CFG, trades=dict(CFG["trades"], flag_value_gap=10))
    ev = evaluate_trade(m, [TradeItem(1, 4, 1), TradeItem(4, 1, 16)], sims=200, seed=1)
    assert any(f["kind"] == "value_gap" for f in ev.flags)
    assert ev.valid  # flagged, not blocked


def test_suggestions_are_mutually_beneficial_and_ranked_by_the_smaller_gain():
    m = league()
    for p in m.rosters[1]:  # team 1: all scoring, no defense; team 2: the reverse
        m.players[p].per_game.update(stl=0.3, blk=0.1)
    for p in m.rosters[2]:
        m.players[p].per_game.update(pts=6.0, fg3m=0.3, stl=2.5, blk=2.0)
    res = suggest_trades(m, 1, baseline(m, 0, 0))
    for r in res:
        assert r["delta_me"] > 0 and r["delta_them"] > 0
    assert [r["fairness"] for r in res] == sorted((r["fairness"] for r in res), reverse=True)


# ---------------------------------------------------------------- workflow in the database

@pytest.fixture
def trade_league(db_url):
    """A 2-team league on recorded fixtures, with a session factory bound to the test database."""
    from fh.ingest.leagues import create_league
    from .test_phase3 import small_league_setup
    with session_scope(db_url) as s:
        small_league_setup(s)
        ids = [pid for (pid,) in s.execute(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))][:10]
        settings = LeagueSettings(num_teams=2, roster_slots={"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 1, "IR": 1},
                                  playoff_teams=1, regular_season_weeks=10, trade_review_mode="none", trade_lock="none")
        lg = create_league(s, "T", settings, ["A", "B"], [ids[:4], ids[4:8]])
        a, b = s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id).order_by(FantasyTeam.fantasy_team_id))
        info = {"league_id": lg.league_id, "a": a.fantasy_team_id, "b": b.fantasy_team_id, "ids": ids}
    return info, (lambda: session_scope(db_url))


def _league(s, info):
    from fh.db import League
    return s.get(League, info["league_id"])


def _set(s, info, **settings):
    lg = _league(s, info)
    lg.settings = {**lg.settings, **settings}


def _propose(sf, info, give, get, drops=None, now=None):
    from fh.ingest import trades as wf
    with sf() as s:
        items = [TradeItem(info["a"], info["b"], p) for p in give] + [TradeItem(info["b"], info["a"], p) for p in get]
        return wf.propose(s, _league(s, info), info["a"], items, drops, now=now).trade_id


def _status(sf, tid):
    with sf() as s:
        return s.get(Trade, tid).status


def test_full_happy_path_with_audit_and_notifications(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    ids = info["ids"]
    tid = _propose(sf, info, [ids[0]], [ids[4]])
    with sf() as s:
        wf.accept(s, tid, info["b"])
    assert wf.process_trade(sf, tid) == "PROCESSED"
    with sf() as s:
        assert s.get(RosterEntry, (info["b"], ids[0])) and s.get(RosterEntry, (info["a"], ids[4]))
        steps = [a.to_status for a in s.scalars(select(TradeAuditLog).where(TradeAuditLog.trade_id == tid).order_by(TradeAuditLog.id))]
        assert steps == ["PROPOSED", "ACCEPTED", "PROCESSED"]
        kinds = {n.kind for n in s.scalars(select(Notification).where(Notification.trade_id == tid))}
        assert {"trade_proposed", "trade_accepted", "trade_processed"} <= kinds


def test_only_the_right_team_can_act(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    tid = _propose(sf, info, [info["ids"][0]], [info["ids"][4]])
    with sf() as s:
        with pytest.raises(wf.TradeError):
            wf.accept(s, tid, info["a"])  # the proposer can't accept their own offer
        with pytest.raises(wf.TradeError):
            wf.cancel(s, tid, info["b"])  # only the proposer cancels
    with sf() as s:
        wf.reject(s, tid, info["b"], "no thanks")
    assert _status(sf, tid) == "REJECTED"


def test_offers_expire(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    t0 = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)
    tid = _propose(sf, info, [info["ids"][0]], [info["ids"][4]], now=t0)
    wf.run_due(sf, t0 + timedelta(hours=49))
    assert _status(sf, tid) == "EXPIRED"


def test_revalidation_at_processing_catches_a_dropped_player(trade_league):
    from fh.ingest import trades as wf
    from fh.ingest.leagues import drop_player
    info, sf = trade_league
    ids = info["ids"]
    tid = _propose(sf, info, [ids[0]], [ids[4]])
    with sf() as s:
        _set(s, info, trade_review_mode="commissioner", commissioner_team_id=info["a"])
    with sf() as s:
        wf.accept(s, tid, info["b"])
    with sf() as s:  # during review, B drops the player they were sending
        drop_player(s, s.get(FantasyTeam, info["b"]), ids[4])
    assert wf.approve(sf, tid, info["a"]) == "INVALIDATED"
    with sf() as s:
        assert s.get(RosterEntry, (info["a"], ids[0])) is not None  # nothing moved
        assert "no longer on the sending team" in s.scalars(select(TradeAuditLog.reason).where(
            TradeAuditLog.trade_id == tid, TradeAuditLog.to_status == "INVALIDATED")).one()


def test_concurrent_processing_of_two_trades_sharing_a_player_exactly_one_succeeds(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    ids = info["ids"]
    # Two accepted trades that both send player ids[0]. Accepting the second is normally refused (one accepted
    # trade per player), so force the state directly to test the processing guarantee itself.
    t1 = _propose(sf, info, [ids[0]], [ids[4]])
    t2 = _propose(sf, info, [ids[0]], [ids[5]])
    with sf() as s:
        for tid in (t1, t2):
            tr = s.get(Trade, tid)
            tr.status, tr.accepted_at, tr.review_ends_at = "ACCEPTED", datetime.now(timezone.utc), datetime.now(timezone.utc)
    results = {}
    barrier = threading.Barrier(2)

    def run(tid):
        barrier.wait()
        results[tid] = wf.process_trade(sf, tid)

    threads = [threading.Thread(target=run, args=(t,)) for t in (t1, t2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == ["INVALIDATED", "PROCESSED"]
    with sf() as s:
        assert s.scalar(select(func.count()).select_from(RosterEntry).where(RosterEntry.player_id == ids[0])) == 1


def test_one_accepted_trade_per_player(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    ids = info["ids"]
    with sf() as s:
        _set(s, info, trade_review_mode="commissioner", commissioner_team_id=info["a"])
    t1 = _propose(sf, info, [ids[0]], [ids[4]])
    t2 = _propose(sf, info, [ids[0]], [ids[5]])
    with sf() as s:
        wf.accept(s, t1, info["b"])
    with sf() as s, pytest.raises(wf.TradeError, match="already in accepted trade"):
        wf.accept(s, t2, info["b"])
    # Processing t1 invalidates t2 (it still offers a player who has moved)
    assert wf.approve(sf, t1, info["a"]) == "PROCESSED"
    assert _status(sf, t2) == "INVALIDATED"


def test_commissioner_veto_and_league_vote(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    ids = info["ids"]
    with sf() as s:
        _set(s, info, trade_review_mode="commissioner", commissioner_team_id=info["a"])
    t1 = _propose(sf, info, [ids[0]], [ids[4]])
    with sf() as s:
        wf.accept(s, t1, info["b"])
    with sf() as s:
        with pytest.raises(wf.TradeError):
            wf.veto(s, t1, info["b"])  # not the commissioner
        wf.veto(s, t1, info["a"], "collusion")
    assert _status(sf, t1) == "VETOED"
    with sf() as s:
        _set(s, info, trade_review_mode="league_vote")
    t2 = _propose(sf, info, [ids[1]], [ids[5]])
    with sf() as s:
        wf.accept(s, t2, info["b"])
    with sf() as s, pytest.raises(wf.TradeError, match="don't vote"):
        wf.vote(s, t2, info["a"], "veto")  # involved teams can't vote (2-team league: nobody else can either)
    # Review period ends with no vetoes → processed
    wf.run_due(sf, datetime.now(timezone.utc) + timedelta(hours=25))
    assert _status(sf, t2) == "PROCESSED"


def test_deadline_and_game_lock(trade_league):
    from fh.ingest import trades as wf
    info, sf = trade_league
    ids = info["ids"]
    now = datetime(2026, 11, 23, 22, tzinfo=timezone.utc)
    with sf() as s:
        _set(s, info, trade_deadline=(now - timedelta(hours=1)).isoformat())
    with pytest.raises(wf.TradeError, match="deadline"):
        _propose(sf, info, [ids[0]], [ids[4]], now=now)
    with sf() as s:
        _set(s, info, trade_deadline=None, trade_lock="game_start")
        team = s.get(FantasyTeam, info["a"])
        player_team = s.scalar(select(RosterEntry).where(RosterEntry.player_id == ids[0])).player_id
        from fh.db import Player
        nba = s.get(Player, player_team).nba_team_id
        s.add(NbaGame(season="2026-27", game_date=now.astimezone(wf.EASTERN).date(), start_time_utc=now - timedelta(minutes=30),
                      home_team_id=nba, away_team_id=nba, status="in_progress", source_ids={}))
        del team
    tid = _propose(sf, info, [ids[0]], [ids[4]], now=now)
    with sf() as s:
        wf.accept(s, tid, info["b"], now=now)
    assert wf.process_trade(sf, tid, now) == "DEFERRED"  # his game has started: wait until tomorrow
    assert wf.process_trade(sf, tid, now + timedelta(days=1)) == "PROCESSED"


def test_market_check_the_side_landing_the_best_player_pays_for_him():
    """D57: a trade where the team getting the best player also gets more (Paul George + LaVine for Lendeborg) fails the
    market check; one where it overpays a little passes."""
    from fh.engine.trades import market_check
    m = league()
    # Team 1's star (2.0) for team 2's two 1.3s: team 2 lands the best player but sends less (extra players count less).
    bad = market_check(m, [TradeItem(1, 2, 1), TradeItem(2, 1, 5), TradeItem(2, 1, 6)])
    assert bad["star_team"] == 2 and bad["realistic"] is False
    # Team 3 gives two 1.1s for team 2's 1.3: team 3 lands the best player and overpays for him.
    ok = market_check(m, [TradeItem(3, 2, 9), TradeItem(3, 2, 10), TradeItem(2, 3, 5)])
    assert ok["star_team"] == 3 and ok["realistic"] is True and ok["gives"] >= ok["gets"]
