"""Source adapter interface (brief §2.3). Engine and ingestion code only ever see these types."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


@dataclass
class RawTeam:
    source_team_id: str
    abbreviation: str  # standard NBA abbreviation (adapters translate their own)
    name: str
    color: str | None = None


@dataclass
class RawPlayer:
    source_player_id: str
    full_name: str
    birthdate: date | None
    team_abbr: str | None
    position_group: str | None  # source's own label, e.g. ESPN "G" / "F" / "C"
    status: str = "active"


@dataclass
class RawGame:
    source_game_id: str
    start_time_utc: datetime
    game_date: date  # US Eastern calendar date
    home_abbr: str
    away_abbr: str
    status: str  # scheduled | in_progress | final | postponed
    season_type: int = 2  # 1 preseason, 2 regular season, 3 postseason


@dataclass
class RawGameLog:
    source_game_id: str
    source_player_id: str
    full_name: str
    team_abbr: str
    minutes: float
    stats: dict[str, int] = field(default_factory=dict)  # keys from db.STAT_COLUMNS
    did_not_play: bool = False
    starter: bool | None = None  # in the starting five (None: the source doesn't say)


@dataclass
class RawBoxscore:
    source_game_id: str
    status: str
    lines: list[RawGameLog]


@dataclass
class RawGameStatus:
    source_game_id: str
    status: str
    home_abbr: str
    away_abbr: str
    home_score: int = 0
    away_score: int = 0
    detail: str | None = None  # e.g. "Q3 4:12", "Final"


@dataclass
class RawInjury:
    source_player_id: str
    full_name: str
    team_abbr: str | None
    raw_status: str
    status: str  # normalized: out | doubtful | questionable | day_to_day | probable
    description: str | None
    report_time: datetime
    expected_return: date | None = None  # the source's projected return date, when it gives one


@dataclass
class RawSeasonLine:
    source_player_id: str
    full_name: str
    season: str
    team_abbr: str | None  # "2TM"/"3TM" rows are resolved to the combined line, with the last team kept
    position: str | None
    age: int | None
    games: int
    minutes: float
    totals: dict[str, float]


@dataclass
class RawAdvancedLine:
    source_player_id: str
    season: str
    advanced: dict[str, float]


class StatsSource(Protocol):
    name: str

    def teams(self) -> list[RawTeam]: ...
    def players(self) -> list[RawPlayer]: ...
    def schedule(self, season: str) -> list[RawGame]: ...
    def game_logs(self, season: str, since: date) -> list[RawGameLog]: ...
    def live_boxscore(self, source_game_id: str) -> RawBoxscore: ...
    def scoreboard(self, day: date) -> list[RawGameStatus]: ...


class InjurySource(Protocol):
    name: str

    def injuries(self, as_of: datetime) -> list[RawInjury]: ...


class HistoricalSource(Protocol):
    name: str

    def season_totals(self, season: str) -> list[RawSeasonLine]: ...
    def advanced(self, season: str) -> list[RawAdvancedLine]: ...


def normalize_injury_status(raw: str) -> str:
    s = raw.strip().lower().replace("-", " ")
    if s.startswith("out") or "suspen" in s or s == "injured reserve":
        return "out"
    if s.startswith("doubt"):
        return "doubtful"
    if s.startswith("question"):
        return "questionable"
    if s.startswith("prob"):
        return "probable"
    if "day to day" in s or s == "dtd":
        return "day_to_day"
    return "questionable"  # unknown label: don't assume healthy, don't assume out
