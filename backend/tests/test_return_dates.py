"""ESPN projected return dates: parsed, stored, used for games missed, lineups and values."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from fh.config import load_config
from fh.db import Base, Event, Player, PlayerAvailability, PlayerIdMap, add_missing_columns
from fh.engine.projections import expected_games, games_missed
from fh.engine.valuation import PlayerInput, ValuationSettings, availability_multiplier
from fh.ingest import jobs
from fh.sources.base import RawInjury
from fh.sources.espn import EspnInjurySource

from .conftest import espn_fixture_fetch

CFG = load_config()
ACFG = CFG["availability"]


def test_espn_return_date_is_parsed():
    items = EspnInjurySource(espn_fixture_fetch()).injuries(datetime.now(timezone.utc))
    landale = next(i for i in items if i.full_name == "Jock Landale")
    assert landale.status == "out" and landale.expected_return == date(2026, 11, 27)
    assert all(i.expected_return for i in items)  # every recorded entry carries one


def test_games_missed_counts_team_games_before_the_return_date():
    dates = [date(2026, 11, 23) + timedelta(days=2 * i) for i in range(30)]  # a game every other day
    assert games_missed("out", 30, ACFG, date(2026, 11, 27), dates) == 2  # 23rd and 25th
    assert games_missed("out", 30, ACFG, date(2027, 7, 1), dates) == 30  # out for the season
    assert games_missed("out", 30, ACFG, None, dates) == ACFG["out_default_games_missed"]  # no date: default
    assert games_missed("day_to_day", 30, ACFG, date(2026, 11, 27), dates) == 0
    exp, p_next = expected_games("out", 30, 0.9, ACFG, date(2026, 11, 27), dates)
    assert exp == pytest.approx(28 * 0.9) and p_next == 0.0


def test_out_penalty_scales_with_share_of_season_missed():
    src = CFG["valuation"]["sources"]["model"]
    full = CFG["valuation"]["availability"]["full_credit_rate"]

    def m(share, fmt="redraft"):
        return availability_multiplier(PlayerInput(1, 25, ["C"], {}, 50, 0.9, "out", share), src, fmt, full)

    healthy = availability_multiplier(PlayerInput(1, 25, ["C"], {}, 50, 0.9, "healthy"), src, "redraft", full)
    c = src["out_curve"]
    assert m(0.03) == pytest.approx(healthy * (1 - 0.03 ** c))  # back in a couple of games: barely penalized
    assert m(0.25) == pytest.approx(healthy * (1 - 0.25 ** c))  # out a quarter of the season (curved, D47)
    assert m(0.25) > healthy * 0.9  # …costs well under a tenth of his value
    assert m(1.0) == pytest.approx(healthy * src["out_redraft_season"])  # out for the season (redraft)
    assert m(0.03) > m(0.5) > m(1.0)
    assert m(1.0, "dynasty") == pytest.approx(healthy * src["out_dynasty"])  # dynasty: the long view
    unknown = availability_multiplier(PlayerInput(1, 25, ["C"], {}, 50, 0.9, "out", None), src, "redraft", full)
    assert unknown == pytest.approx(healthy * src["out_redraft"])  # no date: the original rule


def test_lineups_sit_out_players_until_their_return_date():
    from fh.engine.league import LeagueSettings, Week
    from fh.engine.model import LeagueModel, PlayerModel, lineup_players
    start = date(2026, 11, 23)
    days = [start + timedelta(days=i) for i in range(10)]
    playing = {d: {"DEN"} for d in days}
    p = PlayerModel(1, "X", ["C"], "DEN", 5.0, 80.0, {}, {}, {}, 1.0, "out", expected_return=date(2026, 11, 27))
    m = LeagueModel(LeagueSettings(num_teams=2), [1, 2], {1: "A", 2: "B"}, {1: [1], 2: []}, {1: [], 2: []}, {}, {1: p},
                    [Week(1, days[0], days[-1])], playing, start, start, {}, {}, {}, {}, 0, {}, CFG)
    lp = lineup_players(m, [1], start)[0]
    assert [lp.p(d) for d in days[:5]] == [0.0, 0.0, 0.0, 0.0, 1.0]  # out the 23rd–26th, back the 27th


def test_sync_stores_return_date_and_emits_event_when_it_moves(session):
    from .test_jobs import FixtureEspn
    jobs.sync_players_rosters(session, FixtureEspn())
    jokic = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    espn_id = session.scalar(select(PlayerIdMap.source_player_id).where(PlayerIdMap.player_id == jokic.player_id))

    class Feed:
        name = "espn"
        ret = date(2026, 12, 1)

        def injuries(self, as_of):
            return [RawInjury(espn_id, "Nikola Jokic", "DEN", "Out", "out", "knee", as_of, self.ret)]

    feed = Feed()
    jobs.sync_injuries(session, feed)
    assert session.get(PlayerAvailability, jokic.player_id).expected_return == date(2026, 12, 1)
    n = len(list(session.scalars(select(Event))))
    jobs.sync_injuries(session, feed)
    assert len(list(session.scalars(select(Event)))) == n  # nothing changed: no new event
    feed.ret = date(2026, 12, 15)  # still Out, timeline pushed back
    jobs.sync_injuries(session, feed)
    last = list(session.scalars(select(Event)))[-1]
    assert last.payload["expected_return"] == "2026-12-15"


def test_additive_migration_adds_new_nullable_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(eng)
    with eng.begin() as c:  # simulate a database created before the return-date columns existed
        c.execute(text("ALTER TABLE player_projections DROP COLUMN missed_share"))
    added = add_missing_columns(eng)
    assert "player_projections.missed_share" in added
    assert "missed_share" in {c["name"] for c in inspect(eng).get_columns("player_projections")}
