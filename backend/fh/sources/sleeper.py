"""Sleeper fantasy basketball leagues (public read-only API, no sign-in needed): league settings, teams, rosters,
weekly matchups and transactions (D75).

Sleeper basketball leagues are points leagues. Their default "lock-in" mode counts one game per player per week
(`settings.game_mode`), which the engine models separately (engine/lockin.py).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .http import SourceError

BASE = "https://api.sleeper.app/v1"

Fetch = Callable[[str], tuple[int, Any]]

# Sleeper scoring keys -> ours (valuation.PTS_STATS). Bonus keys map to per-game bonus events (engine/bonuses.py).
SCORING_MAP = {
    "pts": "pts", "reb": "reb", "ast": "ast", "stl": "stl", "blk": "blk", "to": "tov", "tpm": "tpm",
    "fgm": "fgm", "fga": "fga", "ftm": "ftm", "fta": "fta",
    "dd": "dd", "td": "td", "bonus_pt_40p": "pts40", "bonus_pt_50p": "pts50",
    "bonus_reb_20p": "reb20", "bonus_ast_15p": "ast15",
}
# Readable names for scoring rules we can't model yet (shown on the league page).
UNSUPPORTED_NAMES = {"ff": "flagrant fouls", "tf": "technical fouls", "fgmi": "missed field goals", "ftmi": "missed free throws",
                     "tpa": "3-point attempts", "tpmi": "missed 3-pointers", "oreb": "offensive rebounds", "dreb": "defensive rebounds",
                     "pf": "personal fouls"}
# Sleeper roster slots -> ours.
SLOT_MAP = {"PG": "PG", "SG": "SG", "G": "G", "SF": "SF", "PF": "PF", "F": "F", "C": "C", "UTIL": "UTIL", "BN": "BENCH",
            "SG/SF": "SG/SF", "G/F": "G/F", "PF/C": "PF/C", "F/C": "F/C"}


class SleeperError(SourceError):
    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind  # not_found | unavailable | not_basketball


def http_fetch(url: str) -> tuple[int, Any]:
    with httpx.Client(follow_redirects=True, timeout=20.0) as c:
        r = c.get(url, headers={"User-Agent": "FantasyHoops/0.1", "Accept": "application/json"})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None


def get(path: str, fetch: Fetch = http_fetch) -> Any:
    try:
        status, body = fetch(BASE + path)
    except httpx.HTTPError as e:
        raise SleeperError(f"Couldn't reach Sleeper ({e.__class__.__name__}). Try again in a minute.", "unavailable") from e
    if status == 404:
        raise SleeperError("Sleeper has no such league or user.", "not_found")
    if status >= 400:
        raise SleeperError(f"Sleeper answered HTTP {status}. Try again in a minute.", "unavailable")
    return body


def user_leagues(username: str, season: str, fetch: Fetch = http_fetch) -> list[dict[str, Any]]:
    """A Sleeper user's basketball leagues for a season ('2026' = 2026-27)."""
    user = get(f"/user/{quote(username.strip(), safe='')}", fetch)
    if not user or not user.get("user_id"):
        raise SleeperError(f"No Sleeper user named {username!r}.", "not_found")
    leagues = get(f"/user/{quote(str(user['user_id']), safe='')}/leagues/nba/{season}", fetch) or []
    return [{"league_id": lg["league_id"], "name": lg.get("name"), "teams": lg.get("total_rosters"), "status": lg.get("status"),
             "lock_in": int((lg.get("settings") or {}).get("game_mode") or 0) == 1}
            for lg in leagues]


def user_id_for(username: str, fetch: Fetch = http_fetch) -> str | None:
    try:
        u = get(f"/user/{quote(username.strip(), safe='')}", fetch)
    except SleeperError:
        return None
    return (u or {}).get("user_id")


def players_catalog(cache_dir: Path, fetch: Fetch = http_fetch, max_age_hours: float = 24.0) -> dict[str, dict[str, Any]]:
    """Every NBA player Sleeper knows (about 2.5 MB). Sleeper asks for at most one download a day, so it's cached."""
    path = cache_dir / "sleeper_players_nba.json"
    if path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    body = get("/players/nba", fetch)
    if not isinstance(body, dict):
        if path.exists():
            return json.loads(path.read_text())
        raise SleeperError("Sleeper's player list didn't load.", "unavailable")
    path.write_text(json.dumps({k: {f: v.get(f) for f in ("full_name", "first_name", "last_name", "team", "birth_date",
                                                          "fantasy_positions", "injury_status", "status")}
                                    for k, v in body.items()}))
    return body


@dataclass
class SleeperTeam:
    roster_id: int
    owner_id: str | None
    name: str
    owner_name: str
    players: list[str]
    starters: list[str]
    reserve: list[str]
    wins: int
    losses: int
    ties: int
    fpts: float


@dataclass
class SleeperLeague:
    league_id: str
    name: str
    season: str
    status: str
    lock_in: bool
    num_teams: int
    roster_slots: dict[str, int]
    points_weights: dict[str, float]
    unsupported: list[str]
    playoff_teams: int
    regular_season_weeks: int
    trade_deadline_week: int | None
    current_week: int | None
    teams: list[SleeperTeam]
    acquisition: dict[str, Any]
    raw_settings: dict[str, Any] = field(default_factory=dict)


def parse_league(lg: dict[str, Any], rosters: list[dict[str, Any]], users: list[dict[str, Any]], state: dict[str, Any] | None) -> SleeperLeague:
    if lg.get("sport") not in (None, "nba"):
        raise SleeperError("That Sleeper league isn't a basketball league.", "not_basketball")
    st = lg.get("settings") or {}
    slots: dict[str, int] = {}
    for pos in lg.get("roster_positions") or []:
        ours = SLOT_MAP.get(pos)
        if ours:
            slots[ours] = slots.get(ours, 0) + 1
    slots["IR"] = int(st.get("reserve_slots") or 0)
    weights, unsupported = {}, []
    for k, v in (lg.get("scoring_settings") or {}).items():
        if not v:
            continue
        if k in SCORING_MAP:
            weights[SCORING_MAP[k]] = float(v)
        else:
            unsupported.append(f"{UNSUPPORTED_NAMES.get(k, k)} ({v:+g})")
    by_user = {u["user_id"]: u for u in users}
    teams = []
    for r in rosters:
        u = by_user.get(r.get("owner_id")) or {}
        rs = r.get("settings") or {}
        owner = u.get("display_name") or f"Team {r['roster_id']}"
        teams.append(SleeperTeam(
            roster_id=int(r["roster_id"]), owner_id=r.get("owner_id"),
            name=((u.get("metadata") or {}).get("team_name") or owner)[:64], owner_name=owner,
            players=[p for p in r.get("players") or [] if p], starters=[p for p in r.get("starters") or [] if p and p != "0"],
            reserve=[p for p in r.get("reserve") or [] if p],
            wins=int(rs.get("wins") or 0), losses=int(rs.get("losses") or 0), ties=int(rs.get("ties") or 0),
            fpts=float(rs.get("fpts") or 0) + float(rs.get("fpts_decimal") or 0) / 100,
        ))
    playoff_start = int(st.get("playoff_week_start") or 0)
    season_type = (state or {}).get("season_type")
    week = (state or {}).get("week") if season_type in (None, "regular", "post") else None
    return SleeperLeague(
        league_id=str(lg["league_id"]), name=lg.get("name") or "Sleeper league", season=str(lg.get("season")),
        status=lg.get("status") or "", lock_in=int(st.get("game_mode") or 0) == 1, num_teams=int(lg.get("total_rosters") or len(rosters)),
        roster_slots=slots, points_weights=weights, unsupported=unsupported,
        playoff_teams=int(st.get("playoff_teams") or 6), regular_season_weeks=(playoff_start - 1) if playoff_start > 1 else 20,
        trade_deadline_week=int(st["trade_deadline"]) if st.get("trade_deadline") else None,
        current_week=int(week) if week else None, teams=teams,
        # Same shape as the ESPN rules (pickup limits: Sleeper sets none per week).
        acquisition={"limit": None, "per": "matchup", "scales_with_days": False, "season_limit": None,
                     "type": {0: "WAIVERS", 1: "WAIVERS", 2: "FAAB"}.get(int(st.get("waiver_type") or 0), "WAIVERS"),
                     "waiver_hours": int(st.get("waiver_clear_days") or 0) * 24 or None, "waiver_process_hour": None,
                     "budget": int(st["waiver_budget"]) if int(st.get("waiver_type") or 0) == 2 and st.get("waiver_budget") else None,
                     "minimum_bid": None},
        raw_settings=st,
    )


def fetch_league(league_id: str, fetch: Fetch = http_fetch) -> tuple[dict[str, Any], list, list, dict[str, Any] | None]:
    lg = get(f"/league/{league_id}", fetch)
    if not lg:
        raise SleeperError(f"No Sleeper league {league_id}.", "not_found")
    rosters = get(f"/league/{league_id}/rosters", fetch) or []
    users = get(f"/league/{league_id}/users", fetch) or []
    try:
        state = get("/state/nba", fetch)
    except SleeperError:
        state = None
    return lg, rosters, users, state


def fetch_matchups(league_id: str, week: int, fetch: Fetch = http_fetch) -> list[dict[str, Any]]:
    return get(f"/league/{league_id}/matchups/{week}", fetch) or []


def fetch_transactions(league_id: str, week: int, fetch: Fetch = http_fetch) -> list[dict[str, Any]]:
    return get(f"/league/{league_id}/transactions/{week}", fetch) or []
