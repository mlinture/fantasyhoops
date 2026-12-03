"""Database schema (brief §8, the tables Phases 1–2 need) and session helpers.

Arrays and jsonb columns are stored as JSON so the same schema runs on SQLite (dev) and Postgres.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Iterator

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint, create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import database_url


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- reference data

class NbaTeam(Base):
    __tablename__ = "nba_teams"
    nba_team_id: Mapped[str] = mapped_column(String(4), primary_key=True)  # standard abbreviation, e.g. "DEN"
    abbreviation: Mapped[str] = mapped_column(String(4))
    name: Mapped[str] = mapped_column(String(64))
    color: Mapped[str | None] = mapped_column(String(8))
    source_ids: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)


class Player(Base):
    __tablename__ = "players"
    player_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    full_name: Mapped[str] = mapped_column(String(96))
    normalized_name: Mapped[str] = mapped_column(String(96), index=True)
    birthdate: Mapped[date | None] = mapped_column(Date)
    positions: Mapped[list[str]] = mapped_column(JSON, default=list)  # from the NBA roster feed, e.g. ["SG"]
    fantasy_positions: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)  # ESPN fantasy eligibility, e.g. ["PG", "SG"]

    @property
    def eligible(self) -> list[str]:
        """Positions for fantasy purposes: ESPN fantasy eligibility when known, else the roster feed's."""
        return list(self.fantasy_positions or self.positions or [])
    nba_team_id: Mapped[str | None] = mapped_column(ForeignKey("nba_teams.nba_team_id"))
    status: Mapped[str] = mapped_column(String(16), default="active")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PlayerIdMap(Base):
    __tablename__ = "player_id_map"
    __table_args__ = (UniqueConstraint("source", "source_player_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    source_player_id: Mapped[str] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float)
    verified_by_human: Mapped[bool] = mapped_column(Boolean, default=False)


class IdMapReview(Base):
    __tablename__ = "id_map_review"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16))
    source_player_id: Mapped[str] = mapped_column(String(32))
    source_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # name, team, age as the source gave them
    candidate_player_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    reason: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NbaGame(Base):
    __tablename__ = "nba_games"
    game_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    season: Mapped[str] = mapped_column(String(8), index=True)
    game_date: Mapped[date] = mapped_column(Date, index=True)  # US Eastern calendar date
    start_time_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    home_team_id: Mapped[str] = mapped_column(ForeignKey("nba_teams.nba_team_id"))
    away_team_id: Mapped[str] = mapped_column(ForeignKey("nba_teams.nba_team_id"))
    status: Mapped[str] = mapped_column(String(16))  # scheduled | in_progress | final | postponed
    source_ids: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)


class GameIdMap(Base):
    """Lookup from a source's game id to ours (source_ids on nba_games is the same data, for reading)."""
    __tablename__ = "game_id_map"
    __table_args__ = (UniqueConstraint("source", "source_game_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("nba_games.game_id"), index=True)
    source: Mapped[str] = mapped_column(String(16))
    source_game_id: Mapped[str] = mapped_column(String(32))


# ---------------------------------------------------------------- stats

class RawPayload(Base):
    __tablename__ = "raw_payloads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16), index=True)
    endpoint: Mapped[str] = mapped_column(String(256))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status_code: Mapped[int | None] = mapped_column(Integer)
    body_gz: Mapped[bytes] = mapped_column(LargeBinary)  # gzip of the response body exactly as received
    parse_status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ok | error


STAT_COLUMNS = ("pts", "reb", "ast", "stl", "blk", "tov", "fgm", "fga", "ftm", "fta", "fg3m", "fg3a", "oreb", "dreb", "pf")


class GameLog(Base):
    __tablename__ = "game_logs"
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("nba_games.game_id"), primary_key=True)
    minutes: Mapped[float] = mapped_column(Float, default=0)
    pts: Mapped[int] = mapped_column(Integer, default=0)
    reb: Mapped[int] = mapped_column(Integer, default=0)
    ast: Mapped[int] = mapped_column(Integer, default=0)
    stl: Mapped[int] = mapped_column(Integer, default=0)
    blk: Mapped[int] = mapped_column(Integer, default=0)
    tov: Mapped[int] = mapped_column(Integer, default=0)
    fgm: Mapped[int] = mapped_column(Integer, default=0)
    fga: Mapped[int] = mapped_column(Integer, default=0)
    ftm: Mapped[int] = mapped_column(Integer, default=0)
    fta: Mapped[int] = mapped_column(Integer, default=0)
    fg3m: Mapped[int] = mapped_column(Integer, default=0)
    fg3a: Mapped[int] = mapped_column(Integer, default=0)
    oreb: Mapped[int] = mapped_column(Integer, default=0)
    dreb: Mapped[int] = mapped_column(Integer, default=0)
    pf: Mapped[int] = mapped_column(Integer, default=0)
    did_not_play: Mapped[bool] = mapped_column(Boolean, default=False)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)
    team_id: Mapped[str | None] = mapped_column(String(4), nullable=True)  # his team in this game (trades move players)
    starter: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class HistoricalSeasonLine(Base):
    __tablename__ = "historical_season_lines"
    __table_args__ = (UniqueConstraint("player_id", "season", "source"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)
    season: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(16))
    team: Mapped[str | None] = mapped_column(String(8))
    position: Mapped[str | None] = mapped_column(String(8))
    age: Mapped[int | None] = mapped_column(Integer)
    games: Mapped[int] = mapped_column(Integer, default=0)
    minutes: Mapped[float] = mapped_column(Float, default=0)
    totals: Mapped[dict[str, float]] = mapped_column(JSON, default=dict)  # season totals keyed like STAT_COLUMNS
    advanced: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class InjuryReport(Base):
    __tablename__ = "injury_reports"
    __table_args__ = (UniqueConstraint("player_id", "source", "report_time", "status"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)
    status: Mapped[str] = mapped_column(String(24))  # normalized: out | doubtful | questionable | day_to_day | probable
    raw_status: Mapped[str] = mapped_column(String(48))
    description: Mapped[str | None] = mapped_column(Text)
    report_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(16))
    expected_return: Mapped[date | None] = mapped_column(Date)


class PlayerAvailability(Base):
    __tablename__ = "player_availability"
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    current_status: Mapped[str] = mapped_column(String(24), default="healthy")
    expected_return: Mapped[date | None] = mapped_column(Date)
    manual_override: Mapped[str | None] = mapped_column(String(24))
    override_by: Mapped[str | None] = mapped_column(String(64))
    long_term: Mapped[str | None] = mapped_column(String(16), nullable=True)  # season | career, from the injury note (D61)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)  # the source's latest injury note
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class StatusFlag(Base):
    """A possible change in a player's status found in the news or expert takes (D62), waiting for a quick confirm.
    Confirming applies the matching availability override; dismissing ignores it."""
    __tablename__ = "status_flags"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(128), unique=True)  # source item + player + kind: never flagged twice
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)
    source: Mapped[str] = mapped_column(String(16))  # espn_news | locked_on
    kind: Mapped[str] = mapped_column(String(16))  # career | season | suspended | waived | traded
    headline: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | confirmed | dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NewsItem(Base):
    """A news item the news agent has already read (D68): never sent to the model twice."""
    __tablename__ = "news_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(128), unique=True)  # espn:<article id> | injury:<report id>
    source: Mapped[str] = mapped_column(String(16))
    headline: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updates: Mapped[int] = mapped_column(Integer, default=0)  # adjustments it produced


class NewsAdjustment(Base):
    """A change the news agent read in the news and applied to the projections (D68): an injury timeline, a minutes
    limit, a trade, a retirement. Active until it expires, the injury feed reports something newer, or an admin
    reverts it. Drastic ones the model isn't sure about wait as 'pending' for an admin."""
    __tablename__ = "news_adjustments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # injury | return | minutes_limit | trade | waived | suspension | season_over | retired | role
    status: Mapped[str | None] = mapped_column(String(24), nullable=True)  # availability status it sets
    expected_return: Mapped[date | None] = mapped_column(Date, nullable=True)
    minutes_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_team: Mapped[str | None] = mapped_column(String(8), nullable=True)
    confidence: Mapped[str] = mapped_column(String(8), default="medium")
    summary: Mapped[str] = mapped_column(Text)
    headline: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str] = mapped_column(String(12), default="active", index=True)  # active | pending | reverted | expired | superseded | noted
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IngestionRun(Base):
    """One row per job run, for the ingestion-health endpoint and empty-result alerts (brief §2.4)."""
    __tablename__ = "ingestion_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job: Mapped[str] = mapped_column(String(48), index=True)
    source: Mapped[str | None] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | ok | alert | error
    rows: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)


# ---------------------------------------------------------------- engine outputs (versioned)

class ProjectionRun(Base):
    __tablename__ = "projection_runs"
    run_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    data_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    as_of_date: Mapped[date] = mapped_column(Date)  # only games before this date were used
    kind: Mapped[str] = mapped_column(String(16))  # current | checkpoint (weekly history points for value trends)
    config_hash: Mapped[str] = mapped_column(String(16))
    trigger: Mapped[str] = mapped_column(String(32))


class PlayerProjection(Base):
    __tablename__ = "player_projections"
    run_id: Mapped[int] = mapped_column(ForeignKey("projection_runs.run_id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    per_game: Mapped[dict[str, float]] = mapped_column(JSON)
    expected_games: Mapped[float] = mapped_column(Float)
    rest_of_season: Mapped[dict[str, float]] = mapped_column(JSON)
    availability_rate: Mapped[float] = mapped_column(Float)  # historical share of team games played
    p_plays: Mapped[float] = mapped_column(Float)  # current probability of playing a given game
    injury_status: Mapped[str] = mapped_column(String(24))
    games_played: Mapped[int] = mapped_column(Integer)  # this season, up to as_of_date
    expected_return: Mapped[date | None] = mapped_column(Date)  # source's projected return date (Out players)
    games_out: Mapped[int | None] = mapped_column(Integer)  # team games expected to be missed from as_of_date
    missed_share: Mapped[float | None] = mapped_column(Float)  # games_out / team games remaining
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # role signals: minutes ramp, starts, usage


class PlayerValue(Base):
    __tablename__ = "player_values"
    run_id: Mapped[int] = mapped_column(ForeignKey("projection_runs.run_id"), primary_key=True)
    league_id: Mapped[str] = mapped_column(String(64), primary_key=True)  # "default" until leagues exist (Phase 3)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    value: Mapped[float] = mapped_column(Float)  # 12–100 display value
    value_total: Mapped[float] = mapped_column(Float)
    value_per_game: Mapped[float] = mapped_column(Float)
    vorp_total: Mapped[float] = mapped_column(Float)
    vorp_per_game: Mapped[float] = mapped_column(Float)
    z_by_cat: Mapped[dict[str, float]] = mapped_column(JSON)
    rank_total: Mapped[int] = mapped_column(Integer)
    rank_per_game: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------- variance (Phase 3: head-to-head model)

class PlayerVariance(Base):
    """Game-to-game standard deviation per stat for a projection run, shrunk toward the pool for small samples."""
    __tablename__ = "player_variance"
    run_id: Mapped[int] = mapped_column(ForeignKey("projection_runs.run_id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    sd: Mapped[dict[str, float]] = mapped_column(JSON)


# ---------------------------------------------------------------- fantasy leagues (brief §8)

class League(Base):
    __tablename__ = "leagues"
    league_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(96))
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)  # engine.league.LeagueSettings as a dict
    season: Mapped[str] = mapped_column(String(8))
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    # Synced leagues: {"platform": "espn", "league_id", "year", "week_days", "day1", "synced_at", "auth", ...}.
    # "auth" holds the owner's ESPN cookies for private leagues; never returned by the API.
    external: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # The browser (visitor cookie) that imported it; only that browser sees it (D79). None: imported before
    # ownership existed, visible only when running locally until the admin claims it.
    owner_visitor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FantasyTeam(Base):
    __tablename__ = "fantasy_teams"
    fantasy_team_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    owner_user_id: Mapped[str | None] = mapped_column(String(64))  # users/auth arrive later
    name: Mapped[str] = mapped_column(String(64))
    punted_categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    external: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # platform team id, record, seed


class RosterEntry(Base):
    __tablename__ = "roster_entries"
    # league_id is denormalized so one index can enforce "a player is on at most one team per league".
    __table_args__ = (UniqueConstraint("league_id", "player_id", name="uq_roster_player_per_league"),)
    fantasy_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    slot: Mapped[str] = mapped_column(String(8), default="BENCH")  # BENCH or IR; daily starters come from the optimizer
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Matchup(Base):
    __tablename__ = "matchups"
    __table_args__ = (UniqueConstraint("league_id", "week", "team_a", name="uq_matchup_week_team"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    week: Mapped[int] = mapped_column(Integer)
    team_a: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    team_b: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # filled once the week is complete


class LeagueTransaction(Base):
    """A synced league's history from its platform: completed trades and adds/drops."""
    __tablename__ = "league_transactions"
    __table_args__ = (UniqueConstraint("league_id", "external_id", name="uq_league_tx"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    external_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12))  # trade | add | drop | waiver
    status: Mapped[str] = mapped_column(String(16))
    team_ids: Mapped[list[int]] = mapped_column(JSON)  # our fantasy team ids
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # {player_id, espn_player_id, from_team, to_team, type}
    happened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scoring_day: Mapped[int] = mapped_column(Integer, default=0)


class TeamStrength(Base):
    __tablename__ = "team_strength"
    run_id: Mapped[int] = mapped_column(ForeignKey("projection_runs.run_id"), primary_key=True)
    fantasy_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"), primary_key=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    weekly_proj: Mapped[dict[str, Any]] = mapped_column(JSON)  # next week's projected category totals / points
    exp_cat_wins_vs_league: Mapped[float] = mapped_column(Float)  # or win probability vs the average team (points)
    playoff_pct: Mapped[float | None] = mapped_column(Float)
    exp_seed: Mapped[float | None] = mapped_column(Float)
    exp_final_wins: Mapped[float | None] = mapped_column(Float)
    all_play_record: Mapped[dict[str, int]] = mapped_column(JSON)
    record: Mapped[dict[str, int]] = mapped_column(JSON)
    power_score: Mapped[float] = mapped_column(Float)
    power_rank: Mapped[int] = mapped_column(Integer)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------- trades (brief §7, §8)

class Trade(Base):
    __tablename__ = "trades"
    trade_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    proposer_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    counterparty_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    status: Mapped[str] = mapped_column(String(16), index=True)  # PROPOSED ACCEPTED PROCESSED REJECTED CANCELLED EXPIRED VETOED INVALIDATED
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    drops: Mapped[dict[str, list[int]]] = mapped_column(JSON, default=dict)  # team id -> players that team drops to make room
    message: Mapped[str | None] = mapped_column(Text)
    evaluation_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    flags: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    approved_by_commissioner: Mapped[bool] = mapped_column(Boolean, default=False)


class TradeItem(Base):
    __tablename__ = "trade_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.trade_id"), index=True)
    from_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    to_team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), index=True)


class TradeAuditLog(Base):
    __tablename__ = "trade_audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.trade_id"), index=True)
    actor_team_id: Mapped[int | None] = mapped_column(Integer)  # None = the system (expiry, processing jobs)
    actor_role: Mapped[str] = mapped_column(String(16))  # proposer | counterparty | commissioner | league | system
    from_status: Mapped[str | None] = mapped_column(String(16))
    to_status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TradeVote(Base):
    __tablename__ = "trade_votes"
    __table_args__ = (UniqueConstraint("trade_id", "team_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.trade_id"), index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("fantasy_teams.fantasy_team_id"))
    vote: Mapped[str] = mapped_column(String(8))  # veto | approve
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[int] = mapped_column(ForeignKey("leagues.league_id"), index=True)
    team_id: Mapped[int | None] = mapped_column(Integer, index=True)  # None = everyone in the league
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    trade_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------- freshness & live (brief §3, Phase 5)

class Event(Base):
    """GAME_FINAL / INJURY_STATUS_CHANGED queue. Downstream recompute is debounced over these (brief §3)."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class LiveStatLine(Base):
    """In-game stat lines, overwritten on every poll and cleared when the game is finalized."""
    __tablename__ = "live_stat_lines"
    player_id: Mapped[int] = mapped_column(ForeignKey("players.player_id"), primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("nba_games.game_id"), primary_key=True)
    minutes: Mapped[float] = mapped_column(Float, default=0)
    stats: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LiveGame(Base):
    """Latest scoreboard state for today's games (live scores, period, clock)."""
    __tablename__ = "live_games"
    game_id: Mapped[int] = mapped_column(ForeignKey("nba_games.game_id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    home_score: Mapped[int] = mapped_column(Integer, default=0)
    away_score: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[str | None] = mapped_column(String(64))  # e.g. "Q3 4:12", "Final"
    source: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ReconciliationDiff(Base):
    __tablename__ = "reconciliation_diffs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("nba_games.game_id"), index=True)
    player_id: Mapped[int | None] = mapped_column(Integer)
    stat: Mapped[str] = mapped_column(String(16))
    primary_source: Mapped[str] = mapped_column(String(16))
    primary_value: Mapped[float | None] = mapped_column(Float)
    fallback_source: Mapped[str] = mapped_column(String(16))
    fallback_value: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- saved scoring configurations (per visitor)

class SavedScoringConfig(Base):
    """A named scoring setup (categories or point values) a visitor saved. Visitors are anonymous: identified only
    by a random id in an HttpOnly cookie."""
    __tablename__ = "saved_scoring_configs"
    __table_args__ = (UniqueConstraint("visitor_id", "name", name="uq_visitor_config_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    visitor_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(40))
    config: Mapped[dict[str, Any]] = mapped_column(JSON)  # {"scoring": "cats"|"points", "cats": [...], "weights": {...}}
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class VisitorPrefs(Base):
    __tablename__ = "visitor_prefs"
    visitor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_config_id: Mapped[int | None] = mapped_column(Integer)  # last saved or loaded configuration
    active_league_id: Mapped[int | None] = mapped_column(Integer)  # the league last selected
    my_teams: Mapped[dict[str, int] | None] = mapped_column(JSON)  # league id -> the team picked as "yours"
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------- sessions

_engines: dict[str, Any] = {}


def add_missing_columns(engine) -> list[str]:
    """Minimal additive migration: create_all() makes new tables but never alters existing ones, so add any
    nullable column the models have and the database lacks. (Destructive changes would need a real migration tool.)"""
    from sqlalchemy import inspect, text
    added = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have and col.nullable:
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}'))
                    added.append(f"{table.name}.{col.name}")
    return added


def get_engine(url: str | None = None):
    url = url or database_url()
    if url not in _engines:
        if url.startswith("sqlite"):
            # The API, its scheduler and the CLI write to one SQLite file. WAL lets reads go on during a write, and a
            # busy timeout makes a second writer wait instead of failing with "database is locked".
            from sqlalchemy import event
            # Pool: every API worker thread (40) plus the scheduler and cache warm-up can hold a connection at once.
            # The default 5 + 10 ran out on a busy page load: requests waited 30 s, then failed with a 500 (D74).
            eng = create_engine(url, future=True, connect_args={"timeout": 30, "check_same_thread": False},
                                pool_size=20, max_overflow=60, pool_timeout=60)

            @event.listens_for(eng, "connect")
            def _pragmas(conn, _rec):  # noqa: ANN001
                cur = conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA synchronous=NORMAL")
                cur.execute("PRAGMA busy_timeout=30000")
                cur.close()
            _engines[url] = eng
        else:
            _engines[url] = create_engine(url, future=True)
        Base.metadata.create_all(_engines[url])
        add_missing_columns(_engines[url])
    return _engines[url]


@contextmanager
def session_scope(url: str | None = None) -> Iterator[Session]:
    s = sessionmaker(bind=get_engine(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
