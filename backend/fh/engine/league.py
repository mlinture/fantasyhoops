"""League settings, the fantasy week calendar and schedule generation (brief §5.1). Pure functions."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from .valuation import ALL_CATS, NINE_CAT, PTS_STATS, ValuationSettings

ScoringType = Literal["points", "categories_h2h", "roto"]
MatchupFormat = Literal["each_category", "most_categories"]
STARTING_EXCLUDED = ("BENCH", "IR")


@dataclass
class LeagueSettings:
    num_teams: int = 12
    roster_slots: dict[str, int] = field(default_factory=lambda: {"PG": 1, "SG": 1, "G": 1, "SF": 1, "PF": 1, "F": 1, "C": 1, "UTIL": 3, "BENCH": 3, "IR": 2})
    scoring_type: ScoringType = "categories_h2h"
    matchup_format: MatchupFormat = "each_category"
    categories: list[str] = field(default_factory=lambda: list(NINE_CAT))
    points_weights: dict[str, float] = field(default_factory=dict)
    weekly_games_limit: int | None = None
    playoff_teams: int = 6
    regular_season_weeks: int = 21
    trade_review_hours: int = 24
    trade_deadline: datetime | None = None
    trade_review_mode: Literal["none", "commissioner", "league_vote"] = "commissioner"
    commissioner_team_id: int | None = None  # approves/vetoes in commissioner mode (no accounts yet: a team acts as commissioner)
    trade_offer_hours: int = 48  # an unanswered proposal expires after this long
    veto_share: float = 0.5  # league_vote: share of uninvolved teams whose veto votes stop a trade
    trade_lock: Literal["game_start", "none"] = "game_start"
    lock_in: bool = False  # points leagues where one locked game per player counts each week (Sleeper, D75)  # players can't move while their NBA game has started that day

    @property
    def starting_slots(self) -> dict[str, int]:
        return {k: v for k, v in self.roster_slots.items() if k not in STARTING_EXCLUDED and v > 0}

    @property
    def roster_size(self) -> int:
        """Active roster: starters + bench (IR spots don't count)."""
        return sum(v for k, v in self.roster_slots.items() if k != "IR")

    def valuation_settings(self, fmt: str = "redraft", source: str = "model", punt: tuple[str, ...] = ()) -> ValuationSettings:
        """The same engine values players for a league: its own categories / weights, teams and roster size."""
        return ValuationSettings(
            scoring="points" if self.scoring_type == "points" else "cats",
            cats=tuple(self.categories),
            weights=dict(self.points_weights),
            format=fmt,  # type: ignore[arg-type]
            source=source,
            num_teams=self.num_teams,
            roster_spots=self.roster_size,
            punt=punt,
            lock_in=self.lock_in and self.scoring_type == "points",
        )

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["trade_deadline"] = self.trade_deadline.isoformat() if self.trade_deadline else None
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "LeagueSettings":
        d = dict(d)
        if d.get("trade_deadline"):
            d["trade_deadline"] = datetime.fromisoformat(d["trade_deadline"])
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    def validate(self) -> list[str]:
        errs = []
        if not 2 <= self.num_teams <= 30:
            errs.append("num_teams must be 2–30")
        if self.scoring_type in ("categories_h2h", "roto"):
            bad = [c for c in self.categories if c not in ALL_CATS]
            if bad or not self.categories:
                errs.append(f"unknown or empty categories: {bad}")
        if self.scoring_type == "points" and not any(self.points_weights.get(k) for k in PTS_STATS):
            errs.append("points leagues need at least one non-zero points weight")
        if not self.starting_slots:
            errs.append("at least one starting slot is required")
        if not 0 < self.playoff_teams <= self.num_teams:
            errs.append("playoff_teams must be between 1 and num_teams")
        return errs


@dataclass(frozen=True)
class Week:
    number: int
    start: date
    end: date  # inclusive

    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]


def season_weeks(first_game: date, last_game: date) -> list[Week]:
    """Week 1 runs from opening night through the first Sunday; later weeks are Monday–Sunday."""
    weeks: list[Week] = []
    start = first_game
    n = 1
    while start <= last_game:
        end = start + timedelta(days=(6 - start.weekday()))  # through Sunday
        weeks.append(Week(n, start, min(end, last_game)))
        start, n = end + timedelta(days=1), n + 1
    return weeks


def week_of(day: date, weeks: list[Week]) -> Week | None:
    return next((w for w in weeks if w.start <= day <= w.end), None)


def round_robin(team_ids: list[int], num_weeks: int) -> list[list[tuple[int, int]]]:
    """Circle-method round robin, repeated until num_weeks is filled. Odd team counts get a bye (None-free:
    the bye team simply has no matchup that week)."""
    teams = list(team_ids)
    bye = None
    if len(teams) % 2:
        teams.append(-1)
        bye = -1
    n = len(teams)
    rounds = []
    rot = teams[1:]
    for _ in range(n - 1):
        current = [teams[0]] + rot
        pairs = [(current[i], current[n - 1 - i]) for i in range(n // 2)]
        rounds.append([(a, b) for a, b in pairs if bye not in (a, b)])
        rot = rot[-1:] + rot[:-1]
    return [rounds[w % len(rounds)] for w in range(num_weeks)]
