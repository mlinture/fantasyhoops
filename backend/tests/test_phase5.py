"""Phase 5: a simulated game day replayed from recorded fixtures, events, debounced recompute, failover,
reconciliation and data_as_of (brief acceptance criteria)."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from fh.db import (
    Event, GameIdMap, GameLog, IngestionRun, LiveGame, LiveStatLine, NbaGame, NbaTeam, Player, PlayerIdMap,
    PlayerProjection, ProjectionRun, ReconciliationDiff,
)
from fh.ingest import jobs
from fh.ingest.live import finalize_game, poll_live, process_events, reconcile_sources
from fh.ingest.recompute import data_as_of
from fh.sources.base import RawInjury
from fh.sources.espn import EspnCdnSource, EspnSource
from fh.sources.failover import FailoverLive

from .conftest import FIX

GAME = "401909305"  # CHA @ ATL, 2026-11-20, recorded final
TIP = datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc)


def summary(state: str) -> str:
    """The recorded final box score, optionally rewound to 'in progress' (same players and stats)."""
    d = json.loads((FIX / "espn" / f"summary_{GAME}.json").read_text())
    if state == "in":
        st = d["header"]["competitions"][0]["status"]["type"]
        st.update({"name": "STATUS_IN_PROGRESS", "state": "in", "completed": False, "shortDetail": "Q3 4:12"})
    return json.dumps(d)


def scoreboard(state: str) -> str:
    d = json.loads((FIX / "espn" / "scoreboard_20261120.json").read_text())
    d["events"] = [e for e in d["events"] if e["id"] == GAME]
    if state == "in":
        st = d["events"][0]["competitions"][0]["status"]["type"]
        st.update({"name": "STATUS_IN_PROGRESS", "state": "in", "completed": False, "shortDetail": "Q3 4:12"})
    return json.dumps(d)


class Replay(EspnSource):
    """ESPN parsing over recorded payloads; `state` switches the game between in-progress and final."""

    def __init__(self):
        self.state = "in"
        super().__init__(self._fetch)

    def _fetch(self, url, params):
        if url.endswith("/scoreboard"):
            return scoreboard(self.state)
        if url.endswith("/summary"):
            return summary(self.state)
        raise AssertionError(url)


@pytest.fixture
def game_day(session):
    """Our usual fixture league plus the recorded ATL–CHA game on the schedule, not yet played."""
    from .test_phase3 import small_league_setup
    small_league_setup(session)
    for abbr in ("ATL", "CHA"):
        if session.get(NbaTeam, abbr) is None:
            session.add(NbaTeam(nba_team_id=abbr, abbreviation=abbr, name=abbr))
    # The fixture league already finalized this box score; start the replay from a clean, unplayed game.
    g = session.scalar(select(NbaGame).join(GameIdMap, GameIdMap.game_id == NbaGame.game_id).where(GameIdMap.source_game_id == GAME))
    if g is None:
        g = NbaGame(season="2026-27", game_date=date(2026, 11, 20), start_time_utc=TIP, home_team_id="ATL", away_team_id="CHA",
                    status="scheduled", source_ids={"espn": GAME})
        session.add(g)
        session.flush()
        session.add(GameIdMap(game_id=g.game_id, source="espn", source_game_id=GAME))
    else:
        session.query(GameLog).filter(GameLog.game_id == g.game_id).delete()
        g.status, g.start_time_utc, g.game_date = "scheduled", TIP, date(2026, 11, 20)
    session.query(Event).delete()
    session.commit()
    return g


def test_simulated_game_day_updates_rankings_within_five_minutes(session, game_day):
    src = Replay()
    t = TIP + timedelta(hours=1)
    # 1. In progress: live lines are written, nothing final yet.
    out = poll_live(session, FailoverLive(src, None), now=t)
    assert out["polled"] == 1
    assert session.get(LiveGame, game_day.game_id).status == "in_progress"
    assert session.scalar(select(func.count()).select_from(LiveStatLine)) >= 20  # everyone who got into the game
    assert session.scalar(select(func.count()).select_from(GameLog).where(GameLog.game_id == game_day.game_id)) == 0

    # 2. The game ends: official final box score, live lines cleared, GAME_FINAL emitted.
    src.state = "final"
    t_final = t + timedelta(hours=1, minutes=30)
    out = poll_live(session, FailoverLive(src, None), now=t_final)
    assert out["finalized"] == 1
    assert session.scalar(select(func.count()).select_from(LiveStatLine)) == 0
    assert session.scalar(select(func.count()).select_from(GameLog).where(GameLog.game_id == game_day.game_id)) > 20
    assert [e.type for e in session.scalars(select(Event))] == ["GAME_FINAL"]
    session.commit()

    # 3. Debounced recompute: not immediately, but well within 5 minutes.
    before = session.scalar(select(func.max(ProjectionRun.run_id)))
    assert process_events(session, now=t_final + timedelta(seconds=10))["processed"] == 0
    res = process_events(session, now=t_final + timedelta(seconds=75))
    assert res["processed"] == 1 and res["run_id"] > before
    run = session.get(ProjectionRun, res["run_id"])
    assert run.trigger.startswith("events:")
    # The finished game is in the new projections: Moussa Diabate (21 pts, 15 reb) now has a game logged.
    diabate = session.scalar(select(Player).where(Player.normalized_name == "moussa diabate"))
    assert session.get(PlayerProjection, (run.run_id, diabate.player_id)).games_played >= 1


def test_events_are_debounced_into_one_recompute(session, game_day):
    now = datetime.now(timezone.utc)
    for i in range(3):
        session.add(Event(type="INJURY_STATUS_CHANGED", payload={"player_id": i}, created_at=now - timedelta(seconds=90 - i)))
    session.commit()
    runs = session.scalar(select(func.count()).select_from(ProjectionRun))
    assert process_events(session, now=now)["processed"] == 3
    assert session.scalar(select(func.count()).select_from(ProjectionRun)) == runs + 1
    assert process_events(session, now=now)["processed"] == 0  # idempotent: nothing left to do


def test_injury_change_updates_projection_and_trade_evaluation(session, game_day):
    from fh.db import FantasyTeam
    from fh.engine.league import LeagueSettings
    from fh.engine.trades import TradeItem
    from fh.ingest.leagues import create_league
    from fh.ingest.trades import evaluate
    jokic = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    ids = [pid for (pid,) in session.execute(select(PlayerIdMap.player_id).where(PlayerIdMap.source == "bbref"))]
    others = [p for p in ids if p != jokic.player_id][:7]
    settings = LeagueSettings(num_teams=2, roster_slots={"G": 1, "F": 1, "C": 1, "UTIL": 1, "BENCH": 0, "IR": 1},
                              playoff_teams=1, regular_season_weeks=10)
    lg = create_league(session, "I", settings, ["A", "B"], [[jokic.player_id] + others[:3], others[3:7]])
    a, b = session.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id).order_by(FantasyTeam.fantasy_team_id))
    trade = [TradeItem(a.fantasy_team_id, b.fantasy_team_id, jokic.player_id), TradeItem(b.fantasy_team_id, a.fantasy_team_id, others[3])]
    session.commit()
    healthy = evaluate(session, lg, trade, today=date(2026, 11, 23), sims=0)

    espn_id = session.scalar(select(PlayerIdMap.source_player_id).where(PlayerIdMap.player_id == jokic.player_id, PlayerIdMap.source == "espn"))

    class OneInjury:
        name = "espn"

        def injuries(self, as_of):
            return [RawInjury(espn_id, "Nikola Jokic", "DEN", "Out", "out", "knee", as_of)]

    jobs.sync_injuries(session, OneInjury())
    events = list(session.scalars(select(Event).where(Event.type == "INJURY_STATUS_CHANGED")))
    assert events and events[-1].payload == {"player_id": jokic.player_id, "from": "healthy", "to": "out"}
    session.commit()
    res = process_events(session, now=datetime.now(timezone.utc) + timedelta(minutes=5))
    pp = session.get(PlayerProjection, (res["run_id"], jokic.player_id))
    assert pp.injury_status == "out" and pp.p_plays == 0.0
    hurt = evaluate(session, lg, trade, today=date(2026, 11, 23), sims=0)
    # Sending an injured Jokic costs team A less than sending a healthy one.
    assert hurt["teams"][str(a.fantasy_team_id)]["delta"] > healthy["teams"][str(a.fantasy_team_id)]["delta"]


def test_killing_the_primary_fails_over_with_a_logged_alert(session, game_day):
    class Dead:
        name = "espn"

        def scoreboard(self, day):
            raise ConnectionError("primary down")

        def live_boxscore(self, gid):
            raise ConnectionError("primary down")

    cdn = EspnCdnSource(lambda url, params: (FIX / "espn_cdn" / f"boxscore_{GAME}.json").read_text()
                        if url.endswith("/boxscore") else scoreboard("in"))
    # The CDN wraps its scoreboard differently; feed it the recorded site scoreboard in CDN form.
    cdn.fetch = lambda url, params: (
        (FIX / "espn_cdn" / f"boxscore_{GAME}.json").read_text() if url.endswith("/boxscore")
        else json.dumps({"content": {"sbData": json.loads(scoreboard("final"))}}))
    from fh.ingest.live import alerting_failover
    src = FailoverLive(Dead(), cdn, alerting_failover(session))
    out = poll_live(session, src, now=TIP + timedelta(hours=3))
    assert out["finalized"] == 1 and src.used_fallback
    alerts = list(session.scalars(select(IngestionRun).where(IngestionRun.job.like("failover:%"))))
    assert alerts and alerts[0].status == "alert" and "primary down" in alerts[0].message


def test_reconciliation_logs_differences_and_keeps_the_primary(session, game_day):
    src = Replay()
    src.state = "final"
    finalize_game(session, src, game_day)
    session.commit()
    clean = EspnCdnSource(lambda url, params: (FIX / "espn_cdn" / f"boxscore_{GAME}.json").read_text())
    assert reconcile_sources(session, clean, date(2026, 11, 20))["diffs"] == 0

    tampered = json.loads((FIX / "espn_cdn" / f"boxscore_{GAME}.json").read_text())
    tampered["gamepackageJSON"]["boxscore"]["players"][0]["statistics"][0]["athletes"][0]["stats"][1] = "99"  # points
    bad = EspnCdnSource(lambda url, params: json.dumps(tampered))
    reconcile_sources(session, bad, date(2026, 11, 20))
    # (The fake fallback answers every game id with this game's box, so other games that day also log
    # differences; only this game's are checked.)
    diffs = list(session.scalars(select(ReconciliationDiff).where(ReconciliationDiff.game_id == game_day.game_id)))
    assert len(diffs) == 1
    d = diffs[0]
    assert d.stat == "pts" and d.fallback_value == 99 and d.primary_value != 99
    run = session.scalar(select(IngestionRun).where(IngestionRun.job == "reconcile_sources").order_by(IngestionRun.id.desc()))
    assert run.status == "alert"


def test_data_as_of_is_the_latest_successful_ingestion(session, game_day):
    src = Replay()
    src.state = "final"
    poll_live(session, FailoverLive(src, None), now=TIP + timedelta(hours=3))
    latest = session.scalar(select(func.max(IngestionRun.finished_at)).where(IngestionRun.status == "ok"))
    assert data_as_of(session).replace(tzinfo=None) == latest.replace(tzinfo=None)


def test_polling_is_idle_when_no_game_is_on(session, game_day):
    class Boom:
        name = "espn"

        def scoreboard(self, day):
            raise AssertionError("should not fetch")

    assert poll_live(session, Boom(), now=TIP - timedelta(hours=5)) == {"polled": 0, "finalized": 0}


def test_empty_scoreboard_during_scheduled_games_is_an_alert(session, game_day):
    class Empty:
        name = "espn"

        def scoreboard(self, day):
            return []

    with pytest.raises(jobs.EmptyResult):
        poll_live(session, Empty(), now=TIP + timedelta(minutes=20))
    run = session.scalar(select(IngestionRun).where(IngestionRun.job == "poll_live_games").order_by(IngestionRun.id.desc()))
    assert run.status == "alert"


def _unused():  # keep imports honest for linters
    return copy
