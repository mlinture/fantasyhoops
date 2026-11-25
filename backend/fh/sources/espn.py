"""ESPN hidden API adapter (brief §2.2). Undocumented: parse defensively and keep raw payloads.

Serves as the primary stats source while stats.nba.com is unreachable (see DECISIONS.md), and as an injury source.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .base import (
    RawBoxscore, RawGame, RawGameLog, RawGameStatus, RawInjury, RawPlayer, RawTeam, normalize_injury_status,
)

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
SUMMARY = "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
EASTERN = ZoneInfo("America/New_York")

# ESPN's abbreviations → standard NBA abbreviations
ESPN_ABBR = {"GS": "GSW", "NY": "NYK", "NO": "NOP", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}

# Box-score column keys → our stat names (combined "made-attempted" keys handled separately)
BOX_KEYS = {
    "points": "pts", "rebounds": "reb", "assists": "ast", "turnovers": "tov", "steals": "stl", "blocks": "blk",
    "offensiveRebounds": "oreb", "defensiveRebounds": "dreb", "fouls": "pf",
}
BOX_PAIRS = {
    "fieldGoalsMade-fieldGoalsAttempted": ("fgm", "fga"),
    "threePointFieldGoalsMade-threePointFieldGoalsAttempted": ("fg3m", "fg3a"),
    "freeThrowsMade-freeThrowsAttempted": ("ftm", "fta"),
}

Fetch = Callable[[str, dict[str, Any]], str]


def std_abbr(espn_abbr: str) -> str:
    return ESPN_ABBR.get(espn_abbr, espn_abbr)


def _luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def visible_color(primary: str | None, alternate: str | None) -> str | None:
    """The app is dark-themed: near-black team colors (SAS, BKN, several navies) disappear, so use the
    alternate color when the primary is too dark and the alternate is lighter."""
    ok = lambda c: bool(c) and len(c) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in c)  # noqa: E731
    if not ok(primary):
        return alternate if ok(alternate) else None
    if _luminance(primary) < 0.03 and ok(alternate) and _luminance(alternate) > _luminance(primary):
        return alternate
    return primary


def parse_time(s: str) -> datetime:
    # ESPN uses "2026-11-21T00:00Z" (no seconds) and sometimes full ISO.
    s = s.replace("Z", "+00:00")
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}\+", s):
        s = s.replace("+", ":00+", 1)
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def game_status(status_type: dict[str, Any]) -> str:
    name = status_type.get("name", "")
    if "POSTPONED" in name or "CANCELED" in name or "SUSPENDED" in name:
        return "postponed"
    state = status_type.get("state")
    return {"pre": "scheduled", "in": "in_progress", "post": "final"}.get(state, "scheduled")


def _int(x: str) -> int:
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def _minutes(x: str) -> float:
    if not x or x in ("--", "-"):
        return 0.0
    if ":" in x:  # "MM:SS"
        m, s = x.split(":", 1)
        return _int(m) + _int(s) / 60
    try:
        return float(x)
    except ValueError:
        return 0.0


class EspnSource:
    name = "espn"

    def __init__(self, fetch: Fetch):
        self.fetch = fetch

    def _json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return json.loads(self.fetch(url, params or {}))

    # ---------- teams / players

    def teams(self) -> list[RawTeam]:
        d = self._json(f"{SITE}/teams")
        out = []
        for t in d["sports"][0]["leagues"][0]["teams"]:
            t = t["team"]
            out.append(RawTeam(str(t["id"]), std_abbr(t["abbreviation"]), t["displayName"], visible_color(t.get("color"), t.get("alternateColor"))))
        return out

    def roster(self, team: RawTeam) -> list[RawPlayer]:
        d = self._json(f"{SITE}/teams/{team.source_team_id}/roster")
        return [self._player(a, team.abbreviation) for a in d.get("athletes", [])]

    def players(self) -> list[RawPlayer]:
        out: list[RawPlayer] = []
        for t in self.teams():
            out.extend(self.roster(t))
        return out

    @staticmethod
    def _player(a: dict[str, Any], team_abbr: str) -> RawPlayer:
        dob = a.get("dateOfBirth")
        return RawPlayer(
            source_player_id=str(a["id"]),
            full_name=a.get("fullName") or a.get("displayName", ""),
            birthdate=parse_time(dob).date() if dob else None,
            team_abbr=team_abbr,
            position_group=(a.get("position") or {}).get("abbreviation"),
            status=((a.get("status") or {}).get("type") or "active"),
        )

    # ---------- schedule / games

    def team_schedule(self, team: RawTeam, espn_year: int) -> list[RawGame]:
        d = self._json(f"{SITE}/teams/{team.source_team_id}/schedule", {"season": espn_year})
        return [g for g in (self._game(e) for e in d.get("events", [])) if g]

    def schedule(self, season: str) -> list[RawGame]:
        espn_year = int(season[:4]) + 1  # "2026-27" -> 2027
        seen: dict[str, RawGame] = {}
        for t in self.teams():
            for g in self.team_schedule(t, espn_year):
                seen[g.source_game_id] = g
        return sorted(seen.values(), key=lambda g: g.start_time_utc)

    @staticmethod
    def _game(e: dict[str, Any]) -> RawGame | None:
        comp = (e.get("competitions") or [None])[0]
        if not comp:
            return None
        home = next((c for c in comp["competitors"] if c.get("homeAway") == "home"), None)
        away = next((c for c in comp["competitors"] if c.get("homeAway") == "away"), None)
        if not home or not away:
            return None
        start = parse_time(e.get("date") or comp["date"])
        season_type = (e.get("seasonType") or {}).get("type") or (e.get("season") or {}).get("type") or 2
        return RawGame(
            source_game_id=str(e["id"]),
            start_time_utc=start,
            game_date=start.astimezone(EASTERN).date(),
            home_abbr=std_abbr(home["team"]["abbreviation"]),
            away_abbr=std_abbr(away["team"]["abbreviation"]),
            status=game_status(comp.get("status", {}).get("type", {})),
            season_type=int(season_type),
        )

    def scoreboard(self, day: date) -> list[RawGameStatus]:
        d = self._json(f"{SITE}/scoreboard", {"dates": day.strftime("%Y%m%d")})
        return [g for g in (self._status(e) for e in d.get("events", [])) if g]

    @classmethod
    def _status(cls, e: dict[str, Any]) -> RawGameStatus | None:
        g = cls._game(e)
        if not g:
            return None
        comp = e["competitions"][0]
        score = {std_abbr(c["team"]["abbreviation"]): _int(c.get("score", 0) if not isinstance(c.get("score"), dict) else c["score"].get("value", 0))
                 for c in comp["competitors"]}
        detail = (comp.get("status", {}).get("type", {}) or {}).get("shortDetail")
        return RawGameStatus(g.source_game_id, g.status, g.home_abbr, g.away_abbr, score.get(g.home_abbr, 0), score.get(g.away_abbr, 0), detail)

    # ---------- box scores

    def live_boxscore(self, source_game_id: str) -> RawBoxscore:
        d = self._json(SUMMARY, {"event": source_game_id})
        comp = d["header"]["competitions"][0]
        status = game_status(comp["status"]["type"])
        lines: list[RawGameLog] = []
        for team in d.get("boxscore", {}).get("players", []):
            abbr = std_abbr(team["team"]["abbreviation"])
            for block in team.get("statistics", []):
                keys = block.get("keys", [])
                for a in block.get("athletes", []):
                    if not (a.get("athlete") or {}).get("id"):
                        continue  # malformed entry (seen in real payloads): no athlete id, nothing to attribute
                    lines.append(self._line(source_game_id, abbr, keys, a))
        return RawBoxscore(source_game_id, status, lines)

    @staticmethod
    def _line(game_id: str, team_abbr: str, keys: list[str], a: dict[str, Any]) -> RawGameLog:
        ath = a["athlete"]
        raw = a.get("stats") or []
        stats: dict[str, int] = {}
        minutes = 0.0
        for k, v in zip(keys, raw):
            if k == "minutes":
                minutes = _minutes(v)
            elif k in BOX_KEYS:
                stats[BOX_KEYS[k]] = _int(v)
            elif k in BOX_PAIRS and "-" in str(v):
                made, att = str(v).split("-", 1)
                m_key, a_key = BOX_PAIRS[k]
                stats[m_key], stats[a_key] = _int(made), _int(att)
        dnp = bool(a.get("didNotPlay")) or not raw
        starter = bool(a["starter"]) if "starter" in a else None
        return RawGameLog(game_id, str(ath["id"]), ath.get("displayName", ""), team_abbr, minutes, stats, dnp, starter)

    def game_logs(self, season: str, since: date) -> list[RawGameLog]:
        out: list[RawGameLog] = []
        for g in self.schedule(season):
            if g.status == "final" and g.game_date >= since:
                out.extend(self.live_boxscore(g.source_game_id).lines)
        return out


ATHLETE_ID = re.compile(r"/id/(\d+)")


class EspnInjurySource:
    name = "espn"

    def __init__(self, fetch: Fetch):
        self.fetch = fetch

    def injuries(self, as_of: datetime) -> list[RawInjury]:
        d = json.loads(self.fetch(f"{SITE}/injuries", {}))
        out: list[RawInjury] = []
        for team in d.get("injuries", []):
            for inj in team.get("injuries", []):
                ath = inj.get("athlete") or {}
                pid = self._athlete_id(ath)
                if not pid:
                    continue
                raw_status = inj.get("status") or ""
                ret = (inj.get("details") or {}).get("returnDate")
                try:
                    expected_return = date.fromisoformat(ret[:10]) if ret else None
                except ValueError:
                    expected_return = None
                out.append(RawInjury(
                    source_player_id=pid,
                    full_name=ath.get("displayName", ""),
                    team_abbr=None,
                    raw_status=raw_status,
                    status=normalize_injury_status(raw_status),
                    description=inj.get("shortComment") or inj.get("longComment"),
                    report_time=parse_time(inj["date"]) if inj.get("date") else as_of,
                    expected_return=expected_return,
                ))
        return out

    @staticmethod
    def _athlete_id(ath: dict[str, Any]) -> str | None:
        # The injury feed's own "id" is the injury's id; the athlete id is only in the player-card links.
        if ath.get("id"):
            return str(ath["id"])
        for link in ath.get("links", []):
            m = ATHLETE_ID.search(link.get("href", ""))
            if m:
                return m.group(1)
        return None


# ---------------------------------------------------------------- fallback: ESPN's CDN host (Phase 5 failover)

CDN = "https://cdn.espn.com/core/nba"


class EspnCdnSource(EspnSource):
    """ESPN's CDN pages (a separate host from the site API). Same event and box-score shapes, wrapped differently.
    Used as the fallback for live scoring and final box scores; it doesn't serve rosters or schedules."""

    name = "espn_cdn"

    def scoreboard(self, day: date) -> list[RawGameStatus]:
        d = self._json(f"{CDN}/scoreboard", {"xhr": 1, "dates": day.strftime("%Y%m%d")})
        return [g for g in (self._status(e) for e in d.get("content", {}).get("sbData", {}).get("events", [])) if g]

    def live_boxscore(self, source_game_id: str) -> RawBoxscore:
        d = self._json(f"{CDN}/boxscore", {"xhr": 1, "gameId": source_game_id})
        pkg = d.get("gamepackageJSON") or {}
        comp = pkg["header"]["competitions"][0]
        status = game_status(comp["status"]["type"])
        lines: list[RawGameLog] = []
        for team in pkg.get("boxscore", {}).get("players", []):
            abbr = std_abbr(team["team"]["abbreviation"])
            for block in team.get("statistics", []):
                keys = block.get("keys", [])
                for a in block.get("athletes", []):
                    if (a.get("athlete") or {}).get("id"):
                        lines.append(self._line(source_game_id, abbr, keys, a))
        return RawBoxscore(source_game_id, status, lines)

    def teams(self):  # pragma: no cover - not offered by this host
        raise NotImplementedError("espn_cdn is a live/box-score fallback only")
