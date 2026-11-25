"""Ingestion jobs against a temp SQLite database and recorded fixtures."""

from __future__ import annotations

import gzip
from datetime import date, datetime, timezone

import httpx
import pytest
from sqlalchemy import func, select

from fh.db import (
    GameLog, IdMapReview, IngestionRun, InjuryReport, NbaGame, Player, PlayerAvailability, PlayerIdMap, PlayerProjection,
    PlayerValue, RawPayload,
)
from fh.ingest import jobs
from fh.ingest.recompute import nightly_recompute
from fh.sources.base import RawPlayer, RawTeam
from fh.sources.bbref import BBRefHistorical
from fh.sources.espn import EspnInjurySource, EspnSource
from fh.sources.http import HttpFetcher, RateLimiter

from .conftest import FIX, espn_fixture_fetch, no_network


class FixtureEspn(EspnSource):
    """Real ESPN parsing for teams, DEN roster/schedule and box scores. Other teams get synthetic rosters
    (so the ≥300-player sanity check passes) and DEN's schedule stands in for the season schedule."""

    def __init__(self):
        super().__init__(espn_fixture_fetch())

    def roster(self, team: RawTeam) -> list[RawPlayer]:
        if team.abbreviation == "DEN":
            return super().roster(team)
        return [RawPlayer(f"{team.abbreviation}{i}", f"Player {team.abbreviation} {i}", date(1998, 1, 1 + i), team.abbreviation, "G")
                for i in range(12)]

    def schedule(self, season: str):
        den = next(t for t in self.teams() if t.abbreviation == "DEN")
        return self.team_schedule(den, 2027)

    def live_boxscore(self, source_game_id: str):
        return super().live_boxscore("401909305")  # the one recorded box score


def test_rosters_create_players_with_espn_mapping(session):
    n = jobs.sync_players_rosters(session, FixtureEspn())
    assert n == 17 + 29 * 12
    jokic = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    assert jokic.birthdate == date(1995, 2, 19) and jokic.nba_team_id == "DEN" and jokic.positions == ["C"]
    m = session.scalar(select(PlayerIdMap).where(PlayerIdMap.player_id == jokic.player_id))
    assert (m.source, m.confidence) == ("espn", 1.0)
    # Re-running is idempotent
    jobs.sync_players_rosters(session, FixtureEspn())
    assert session.scalar(select(func.count(Player.player_id))) == n


def test_empty_roster_feed_is_an_alert_not_a_success(session):
    class Empty(FixtureEspn):
        def roster(self, team):
            return []
    with pytest.raises(jobs.EmptyResult):
        jobs.sync_players_rosters(session, Empty())
    run = session.scalar(select(IngestionRun).order_by(IngestionRun.id.desc()))
    assert run.status == "alert" and "rostered players" in run.message
    assert session.scalar(select(func.count(Player.player_id))) == 0  # partial write rolled back


def test_bbref_backfill_maps_by_name_and_age_and_queues_the_rest(session):
    jobs.sync_players_rosters(session, FixtureEspn())
    stats = jobs.bbref_backfill(session, BBRefHistorical(no_network, FIX / "bbref"), "2025-26")
    jokic = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    m = session.scalar(select(PlayerIdMap).where(PlayerIdMap.player_id == jokic.player_id, PlayerIdMap.source == "bbref"))
    assert m.source_player_id == "jokicni01" and m.confidence == 1.0
    assert jokic.positions == ["C"]
    # Every real DEN player with a 2025-26 line is mapped (the other 29 rosters are synthetic)
    assert stats["mapped"] == 14
    # Everyone else in the file has no candidate here and waits for review; nothing was guessed
    assert stats["review"] == stats["lines"] - 14
    assert session.scalar(select(func.count(IdMapReview.id))) == stats["review"]


def test_mapping_coverage_metric(session):
    jobs.sync_players_rosters(session, FixtureEspn())
    jobs.bbref_backfill(session, BBRefHistorical(no_network, FIX / "bbref"), "2025-26")
    cov = jobs.mapping_coverage(session)
    assert cov["auto_mapped"] == 14 and cov["coverage"] == 1.0


def test_schedule_and_final_box_scores(session):
    espn = FixtureEspn()
    jobs.sync_players_rosters(session, espn)
    assert jobs.sync_schedule(session, espn, "2026-27") == 80
    done = jobs.finalize_games(session, espn, limit=1)
    assert len(done) == 1
    lines = session.scalars(select(GameLog).where(GameLog.game_id == done[0])).all()
    assert len(lines) > 20 and all(gl.is_final for gl in lines)
    # Box-score players not on any roster are created as free agents, mapped by their ESPN id only
    diabate = session.scalar(select(Player).where(Player.normalized_name == "moussa diabate"))
    assert diabate.status == "free_agent"
    gl = session.get(GameLog, (diabate.player_id, done[0]))
    assert (gl.pts, gl.reb, gl.fgm, gl.fga, gl.minutes) == (21, 15, 9, 12, 30)
    # Already-finalized games aren't fetched again
    assert jobs.finalize_games(session, espn, limit=1) != done


def test_injuries_snapshot_and_availability(session):
    espn = FixtureEspn()
    jobs.sync_players_rosters(session, espn)
    src = EspnInjurySource(espn_fixture_fetch())
    jobs.sync_injuries(session, src)
    # Fixture players aren't on our synthetic rosters, so they wait in review rather than being guessed
    assert session.scalar(select(func.count(IdMapReview.id)).where(IdMapReview.reason == "injury_unknown_player")) > 0
    # Map one and re-run: snapshot stored once, availability set
    p = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    session.add(PlayerIdMap(player_id=p.player_id, source="espn", source_player_id="3146557", confidence=1.0))
    session.commit()
    jobs.sync_injuries(session, src)
    jobs.sync_injuries(session, src)
    assert session.scalar(select(func.count(InjuryReport.id)).where(InjuryReport.player_id == p.player_id)) == 1
    assert session.get(PlayerAvailability, p.player_id).current_status == "out"


def test_raw_payloads_are_stored_gzipped_before_parsing(session):
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text="not json at all")))
    fetch = HttpFetcher("espn", RateLimiter(0), recorder=jobs.payload_recorder(session), client=client).get_text
    with pytest.raises(ValueError):
        EspnSource(fetch).teams()  # parse fails…
    raw = session.scalar(select(RawPayload))
    assert gzip.decompress(raw.body_gz).decode() == "not json at all"  # …but the raw response survived


def test_recompute_end_to_end(session):
    espn = FixtureEspn()
    jobs.sync_players_rosters(session, espn)
    jobs.sync_schedule(session, espn, "2026-27")
    jobs.bbref_backfill(session, BBRefHistorical(no_network, FIX / "bbref"), "2025-26")
    jobs.finalize_games(session, espn, limit=1)
    out = nightly_recompute(session, today=date(2026, 11, 22))
    assert out["ranked"] > 0
    jokic = session.scalar(select(Player).where(Player.normalized_name == "nikola jokic"))
    pp = session.get(PlayerProjection, (out["run_id"], jokic.player_id))
    assert pp.per_game["pts"] > 20 and pp.expected_games > 35  # last season counts half toward availability (BACKTEST.md)
    top = session.scalar(select(PlayerValue).where(PlayerValue.run_id == out["run_id"], PlayerValue.rank_per_game == 1))
    assert top.player_id == jokic.player_id  # the only real superstar in the fixture league
