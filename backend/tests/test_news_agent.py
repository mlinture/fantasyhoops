"""D67 teammate minutes and D68 news agent."""

import json
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from fh.engine.teammates import Mate, teammate_minutes

TC = {"absent_share": 0.5, "return_share": 0.25, "return_threshold": 0.25, "min_change": 0.1, "min_minutes": 12,
      "min_games": 5, "max_minutes": 42, "position_weights": [1.0, 0.5, 0.2, 0.05]}


def mate(pid, pos, mpg, ros=1.0, near=1.0, shares=None, recent=True, on_team=True, status="healthy"):
    return Mate(player_id=pid, name=f"P{pid}", positions=pos, mpg=mpg, present_ros=ros, present_near=near, status=status,
                recent=recent, on_team=on_team, shares=shares or {}, games=20)


def test_backup_center_gains_when_the_starter_is_out_this_week():
    team = [mate(1, ["C"], 30, ros=0.8, near=0.0, status="out", shares={2: 1, 3: 1}),
            mate(2, ["C"], 20, shares={1: 1.0, 3: 1.0}),
            mate(3, ["PG"], 32, shares={1: 1.0, 2: 1.0})]
    out = teammate_minutes(team, TC)
    assert out[2]["near"] > 3 * out[3]["near"] > 0  # the same-position backup gets most of it
    assert out[2]["near"] > out[2]["ros"] > 0  # a short absence matters this week, little over the season
    assert out[2]["because"][0]["name"] == "P1"


def test_returning_or_new_teammate_takes_minutes_back():
    team = [mate(1, ["SG"], 30, shares={2: 0.2}),  # played in only 20% of P2's games, a regular from here
            mate(2, ["SG"], 26, shares={1: 0.2})]
    out = teammate_minutes(team, TC)
    assert out[2]["ros"] < 0 and out[2]["near"] < 0


def test_long_absence_already_in_recent_games_moves_nothing():
    team = [mate(1, ["SF"], 30, ros=0.5, near=0.0, status="out", recent=False, shares={2: 0.9}),
            mate(2, ["SF"], 24, shares={1: 0.3})]
    assert 2 not in teammate_minutes(team, TC) or teammate_minutes(team, TC)[2]["near"] <= 0


def _players(session):
    from fh.db import NbaTeam, Player, PlayerAvailability
    for t in ("MIL", "NOP", "BOS"):
        session.add(NbaTeam(nba_team_id=t, abbreviation=t, name=t))
    session.add(Player(player_id=1, full_name="Myles Turner", normalized_name="myles turner", nba_team_id="MIL", status="active"))
    session.add(Player(player_id=2, full_name="Dejounte Murray", normalized_name="dejounte murray", nba_team_id="NOP", status="active"))
    session.add(Player(player_id=3, full_name="Joe Smith", normalized_name="joe smith", nba_team_id="BOS", status="active"))
    session.add(PlayerAvailability(player_id=1, current_status="day_to_day"))
    session.flush()


def _note(session, pid, text, when, status="day_to_day"):
    from fh.db import InjuryReport
    session.add(InjuryReport(player_id=pid, status=status, raw_status=status, description=text, report_time=when, source="espn"))
    session.flush()


def test_agent_applies_timelines_trades_and_holds_drastic_unsure_news(session):
    from fh.db import Event, NewsAdjustment, NewsItem, Player
    from fh.ingest.news_agent import run_agent
    _players(session)
    now = datetime(2026, 11, 29, 6, tzinfo=timezone.utc)
    _note(session, 1, "Turner (knee) will be re-evaluated in two weeks.", now - timedelta(hours=1))
    news = {"articles": [
        {"id": 10, "headline": "Pelicans trade Dejounte Murray to Boston", "description": "The deal is done.",
         "published": "2026-11-29T05:00:00Z", "categories": [{"type": "athlete", "athleteId": 2, "description": "Dejounte Murray"}]},
        {"id": 11, "headline": "Celtics may waive Joe Smith", "description": "Rumor.", "published": "2026-11-29T05:00:00Z",
         "categories": [{"type": "athlete", "athleteId": 3, "description": "Joe Smith"}]}]}
    from fh.ingest.jobs import map_player
    map_player(session, 2, "espn", "2", 1.0)
    map_player(session, 3, "espn", "3", 1.0)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        idx = {name: i for i, name in enumerate(["x"])}
        lines = [ln for ln in prompt.split("ITEMS:")[1].split("PLAYERS")[0].splitlines() if ln.startswith("[")]
        item = {k: next(i for i, ln in enumerate(lines) if k in ln) for k in ("Turner", "Murray", "Smith")}
        return json.dumps({"updates": [
            {"item": item["Turner"], "player": "Myles Turner", "kind": "injury", "status": "out", "expected_return": "2026-12-13",
             "confidence": "high", "summary": "Turner is out about two weeks with a knee injury."},
            {"item": item["Murray"], "player": "Dejounte Murray", "kind": "trade", "new_team": "BOS", "confidence": "high",
             "summary": "Murray was traded to Boston."},
            {"item": item["Smith"], "player": "Joe Smith", "kind": "waived", "confidence": "low", "summary": "Smith may be waived."},
        ]})

    out = run_agent(session, ask=ask, fetch_text=lambda url, params: json.dumps(news), now=now,
                    cfg={"season": {"current": "2026-27"}, "news_agent": {"max_items": 40}})
    assert out["applied"] == 2 and out["pending"] == 1
    adj = {a.kind: a for a in session.scalars(select(NewsAdjustment))}
    assert adj["injury"].state == "active" and adj["injury"].expected_return == date(2026, 12, 13)
    assert session.get(Player, 2).nba_team_id == "BOS"  # trades move the player at once
    assert adj["waived"].state == "pending" and session.get(Player, 3).status == "active"  # unsure + drastic: wait
    assert session.scalar(select(Event).where(Event.type == "NEWS_ADJUSTMENT")) is not None
    assert "Myles Turner (MIL, active): day_to_day" in prompts[0]
    # Nothing new: no second model call.
    again = run_agent(session, ask=lambda p: (_ for _ in ()).throw(AssertionError("called")), fetch_text=lambda u, p: json.dumps(news),
                      now=now + timedelta(minutes=20), cfg={"season": {"current": "2026-27"}, "news_agent": {}})
    assert again["items"] == 0
    assert session.scalar(select(NewsItem).where(NewsItem.external_id == "espn:10")).updates == 1


def test_feed_overtakes_news_and_adjustments_expire(session):
    from fh.db import NewsAdjustment
    from fh.ingest.news_agent import housekeeping
    _players(session)
    now = datetime(2026, 11, 29, 6, tzinfo=timezone.utc)
    session.add(NewsAdjustment(player_id=1, kind="injury", status="out", expected_return=date(2026, 12, 13), confidence="high",
                               summary="s", headline="h", source="espn_news", published_at=now - timedelta(hours=2), state="active",
                               expires_at=datetime(2026, 12, 15, tzinfo=timezone.utc)))
    session.add(NewsAdjustment(player_id=3, kind="minutes_limit", minutes_cap=20, confidence="high", summary="s", headline="h",
                               source="espn_news", published_at=now - timedelta(days=11), state="active",
                               expires_at=now - timedelta(days=1)))
    session.flush()
    _note(session, 1, "Turner (knee) is listed as day-to-day.", now - timedelta(hours=3))  # older: doesn't count
    _note(session, 1, "Turner (knee) remains out.", now - timedelta(hours=1), status="out")  # same status, no date: keeps the timeline
    assert housekeeping(session, now) == 1  # only the expired cap
    _note(session, 1, "Turner (knee) has been upgraded to questionable.", now, status="questionable")
    assert housekeeping(session, now) == 1
    states = {a.player_id: a.state for a in session.scalars(select(NewsAdjustment))}
    assert states == {1: "superseded", 3: "expired"}
