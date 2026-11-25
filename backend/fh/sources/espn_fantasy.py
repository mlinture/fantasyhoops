"""ESPN Fantasy Basketball league reader (game code "fba").

GET https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leagues/{id}
    ?view=mSettings&view=mTeam&view=mRoster&view=mMatchupScore&view=mStatus

Public leagues need nothing. Private leagues need the viewer's own `espn_s2` and `SWID` cookies (ESPN has no
OAuth for fantasy). Cookies are sent to ESPN only and never recorded in raw_payloads.

The stat and lineup-slot ids below are the community-documented ones (also used by the `espn-api` package);
ESPN doesn't publish a spec. Anything unrecognised is reported back as unsupported rather than guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

import httpx

from .http import SourceError

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leagues/{league}"
VIEWS = ("mSettings", "mTeam", "mRoster", "mMatchupScore", "mStatus")

# statId → our category / points-stat key (None: shown as unsupported).
STAT_KEY: dict[int, str] = {
    0: "pts", 1: "blk", 2: "stl", 3: "ast", 6: "reb", 11: "tov", 13: "fgm", 14: "fga", 15: "ftm", 16: "fta",
    17: "tpm", 19: "fgp", 20: "ftp",
}
STAT_LABEL: dict[int, str] = {
    0: "PTS", 1: "BLK", 2: "STL", 3: "AST", 4: "OREB", 5: "DREB", 6: "REB", 11: "TO", 13: "FGM", 14: "FGA", 15: "FTM",
    16: "FTA", 17: "3PM", 18: "3PA", 19: "FG%", 20: "FT%", 21: "3P%", 37: "DD", 38: "TD", 40: "MIN", 42: "GP",
}
# lineupSlotId → our roster slot name.
SLOT: dict[int, str] = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F", 7: "SG/SF", 8: "G/F", 9: "PF/C",
                        10: "F/C", 11: "UTIL", 12: "BENCH", 13: "IR"}


class EspnLeagueError(SourceError):
    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind  # private | not_found | unavailable


Fetch = Callable[[str, list[tuple[str, str]], dict[str, str]], tuple[int, Any]]


def http_fetch(url: str, params: list[tuple[str, str]], cookies: dict[str, str]) -> tuple[int, Any]:
    with httpx.Client(follow_redirects=True, timeout=20.0) as c:
        r = c.get(url, params=params, cookies=cookies, headers={"User-Agent": "FantasyHoops/0.1", "Accept": "application/json"})
        try:
            body = r.json()
        except ValueError:
            body = None
        return r.status_code, body


def fetch_league(league_id: str, year: int, espn_s2: str | None = None, swid: str | None = None,
                 fetch: Fetch = http_fetch) -> dict[str, Any]:
    cookies = {}
    if espn_s2 and swid:
        cookies = {"espn_s2": espn_s2.strip(), "SWID": normalize_swid(swid)}
    status, body = fetch(BASE.format(year=year, league=league_id), [("view", v) for v in VIEWS], cookies)
    if status in (401, 403):
        raise EspnLeagueError(
            "ESPN says this league is private. Add your espn_s2 and SWID cookies (see the directions)." if not cookies
            else "ESPN rejected the espn_s2 / SWID cookies. They may be expired or copied incompletely.", "private")
    if status == 404:
        raise EspnLeagueError(f"No ESPN basketball league {league_id} for the {year - 1}-{str(year)[2:]} season.", "not_found")
    if status >= 400 or not isinstance(body, dict):
        raise EspnLeagueError(f"ESPN returned HTTP {status}. Try again in a minute.", "unavailable")
    return body


def normalize_swid(swid: str) -> str:
    s = swid.strip().strip("{}")
    return "{" + s.upper() + "}"


# ---------------------------------------------------------------- parsing

@dataclass
class EspnTeam:
    espn_id: int
    name: str
    abbrev: str | None
    owners: list[str]
    record: dict[str, float]
    seed: int | None
    roster: list[tuple[int, str]]  # (espn player id, our slot: IR or BENCH)
    logo: str | None = None
    owner_names: list[str] = field(default_factory=list)
    lineup: dict[int, str] = field(default_factory=dict)  # espn player id → the slot he's in on ESPN today
    adds_by_period: dict[int, int] = field(default_factory=dict)  # acquisitions per matchup period (pickup limits)
    counts: dict[str, int] = field(default_factory=dict)  # season totals: acquisitions, drops, trades


@dataclass
class EspnMatchup:
    period: int
    home: int
    away: int
    winner: str  # HOME | AWAY | TIE | UNDECIDED
    home_score: dict[str, float]
    away_score: dict[str, float]
    home_wins: float
    away_wins: float
    ties: float


@dataclass
class EspnLeague:
    league_id: str
    year: int
    name: str
    scoring_type: str  # points | categories_h2h | roto
    matchup_format: str  # each_category | most_categories
    categories: list[str]
    points_weights: dict[str, float]
    roster_slots: dict[str, int]
    playoff_teams: int
    regular_season_weeks: int
    period_weeks: dict[int, list[int]]  # matchup period → the calendar weeks it spans (most are one; All-Star can be two)
    observed_days: dict[int, tuple[int, int]]  # matchup period → first/last scoring day seen in its scores (a check)
    final_day: int | None  # last scoring period (day) of the season
    current_day: int | None
    current_period: int | None
    teams: list[EspnTeam]
    matchups: list[EspnMatchup]
    unsupported: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    acquisition: dict[str, Any] = field(default_factory=dict)  # pickup limits, waiver type, budget
    trade: dict[str, Any] = field(default_factory=dict)  # deadline, veto votes
    rules: dict[str, Any] = field(default_factory=dict)  # every other league setting, summarized for display


def league_rules(st: dict[str, Any]) -> dict[str, Any]:
    """The rest of the league's settings, read as-is (shown on the League page; some feed the model directly)."""
    rs, ss, ts = st.get("rosterSettings") or {}, st.get("scheduleSettings") or {}, st.get("tradeSettings") or {}
    return {
        "lineup_lock": rs.get("lineupLocktimeType"), "roster_lock": rs.get("rosterLocktimeType"),
        "bench_unlimited": rs.get("isBenchUnlimited"), "move_limit": None if (rs.get("moveLimit") or -1) < 0 else rs.get("moveLimit"),
        "position_limits": {SLOT.get(int(k), k): v for k, v in (rs.get("positionLimits") or {}).items() if v not in (None, -1, 0)},
        "games_limits": rs.get("lineupSlotStatLimits") or {},
        "matchup_period_weeks": ss.get("matchupPeriodLength"), "playoff_weeks_per_round": ss.get("playoffMatchupPeriodLength"),
        "playoff_seeding_rule": ss.get("playoffSeedingRule"), "playoff_reseed": ss.get("playoffReseed"),
        "divisions": [d.get("name") for d in ss.get("divisions") or []],
        "trade_max": None if (ts.get("max") or -1) < 0 else ts.get("max"), "trade_revision_hours": ts.get("revisionHours"),
        "public": st.get("isPublic"), "size": st.get("size"),
    }


def acquisition_rules(acq: dict[str, Any]) -> dict[str, Any]:
    """Pickup limits as the league sets them. -1 / missing = no limit.

    The limit is always a pool for the whole matchup (no daily cap). With matchupLimitPerScoringPeriod set, ESPN stores
    it as a per-scoring-day rate: the matchup's pool is the rate × its scoring days. Checked against a synced league's
    history (rate 1.0): teams made up to 4 adds in one day, never more than 7 in a 7-day matchup or 6 in the 6-day
    opening week. `matchup_limit(rules, days)` turns this into a number for one matchup."""
    lim = acq.get("matchupAcquisitionLimit")
    lim = None if lim is None or float(lim) < 0 else float(lim)
    season = acq.get("acquisitionLimit")
    return {
        "limit": lim, "per": "matchup", "scales_with_days": bool(acq.get("matchupLimitPerScoringPeriod")),
        "season_limit": None if season is None or float(season) < 0 else float(season),
        "type": acq.get("acquisitionType"), "waiver_hours": acq.get("waiverHours"), "waiver_process_hour": acq.get("waiverProcessHour"),
        "budget": acq.get("acquisitionBudget") if acq.get("isUsingAcquisitionBudget") else None,
        "minimum_bid": acq.get("minimumBid") if acq.get("isUsingAcquisitionBudget") else None,
    }


def matchup_limit(rules: dict[str, Any] | None, days: int) -> int | None:
    """Pickups allowed in a matchup of `days` scoring days (None = no limit)."""
    if not rules or rules.get("limit") is None:
        return None
    lim = float(rules["limit"])
    return int(round(lim * days)) if rules.get("scales_with_days") or rules.get("per") == "day" else int(lim)


def matchup_dates(day1: date, final_day: int, period_weeks: dict[int, list[int]]) -> dict[int, tuple[date, date]]:
    """Calendar dates of each matchup period. ESPN basketball weeks: week 1 runs from day 1 (opening night) through
    the first Sunday, then Monday–Sunday; a matchup period covers one or more of those weeks."""
    last = day1 + timedelta(days=final_day - 1)
    weeks: dict[int, tuple[date, date]] = {}
    start, k = day1, 1
    while start <= last:
        end = min(start + timedelta(days=6 - start.weekday()), last)
        weeks[k] = (start, end)
        start, k = end + timedelta(days=1), k + 1
    out = {}
    for n, ws in period_weeks.items():
        ws = [w for w in ws if w in weeks]
        if ws:
            out[n] = (weeks[min(ws)][0], weeks[max(ws)][1])
    return out


def team_name(t: dict[str, Any]) -> str:
    if t.get("name"):
        return str(t["name"]).strip()
    return f"{t.get('location', '')} {t.get('nickname', '')}".strip() or f"Team {t.get('id')}"


def parse_league(league_id: str, year: int, j: dict[str, Any]) -> EspnLeague:
    st = j.get("settings") or {}
    sc = st.get("scoringSettings") or {}
    kind = sc.get("scoringType", "H2H_CATEGORY")
    unsupported: list[str] = []
    notes: list[str] = []
    items = sc.get("scoringItems") or []

    if kind in ("H2H_POINTS", "TOTAL_SEASON_POINTS"):
        scoring_type, fmt = "points", "each_category"
        weights: dict[str, float] = {}
        for it in items:
            k, pts = STAT_KEY.get(it.get("statId")), float(it.get("points") or 0)
            if k and k not in ("fgp", "ftp"):
                weights[k] = weights.get(k, 0.0) + pts
            elif pts:
                unsupported.append(f"{STAT_LABEL.get(it.get('statId'), 'stat ' + str(it.get('statId')))} ({pts:+g})")
        cats: list[str] = []
        if kind == "TOTAL_SEASON_POINTS":
            notes.append("Season-total points league: modelled as weekly head-to-head points.")
    else:
        scoring_type = "roto" if kind == "ROTO" else "categories_h2h"
        fmt = "most_categories" if kind == "H2H_MOST_CATEGORIES" else "each_category"
        weights = {}
        cats = []
        for it in items:
            k = STAT_KEY.get(it.get("statId"))
            if k in ("fgm", "fga", "fta") or k is None:
                unsupported.append(STAT_LABEL.get(it.get("statId"), f"stat {it.get('statId')}"))
            elif k not in cats:
                cats.append(k)

    slots: dict[str, int] = {}
    for sid, n in ((st.get("rosterSettings") or {}).get("lineupSlotCounts") or {}).items():
        n = int(n or 0)
        if n <= 0:
            continue
        name = SLOT.get(int(sid))
        if name is None:
            notes.append(f"Lineup slot {sid} isn't supported; counted as bench.")
            name = "BENCH"
        slots[name] = slots.get(name, 0) + n

    sched = st.get("scheduleSettings") or {}
    period_weeks = {int(k): [int(x) for x in v] for k, v in (sched.get("matchupPeriods") or {}).items() if v}
    observed: dict[int, list[int]] = {}
    for m in j.get("schedule") or []:
        for side in ("home", "away"):
            days = [int(d) for d in ((m.get(side) or {}).get("pointsByScoringPeriod") or {})]
            if days:
                observed.setdefault(int(m.get("matchupPeriodId") or 0), []).extend(days)
    status = j.get("status") or {}
    members = {mb.get("id"): (mb.get("displayName") or f"{mb.get('firstName', '')} {mb.get('lastName', '')}".strip()) for mb in j.get("members") or []}

    teams = []
    for t in j.get("teams") or []:
        rec = ((t.get("record") or {}).get("overall") or {})
        roster, lineup = [], {}
        for e in ((t.get("roster") or {}).get("entries") or []):
            pid = e.get("playerId") or ((e.get("playerPoolEntry") or {}).get("player") or {}).get("id")
            if pid is not None:
                roster.append((int(pid), "IR" if e.get("lineupSlotId") == 13 else "BENCH"))
                lineup[int(pid)] = SLOT.get(e.get("lineupSlotId"), "BENCH")
        tc = t.get("transactionCounter") or {}
        teams.append(EspnTeam(
            espn_id=int(t["id"]), name=team_name(t), abbrev=t.get("abbrev"), owners=[str(o) for o in t.get("owners") or []],
            record={k: float(rec.get(k) or 0) for k in ("wins", "losses", "ties", "pointsFor", "pointsAgainst", "gamesBack")},
            seed=t.get("playoffSeed"), roster=roster, logo=t.get("logo"),
            owner_names=[members[o] for o in t.get("owners") or [] if members.get(o)], lineup=lineup,
            adds_by_period={int(k): int(v) for k, v in (tc.get("matchupAcquisitionTotals") or {}).items()},
            counts={k: int(tc.get(k) or 0) for k in ("acquisitions", "drops", "trades")}))
    acq = st.get("acquisitionSettings") or {}
    trd = st.get("tradeSettings") or {}

    reg_weeks = int(sched.get("matchupPeriodCount") or 0) or max([m.get("matchupPeriodId", 0) for m in j.get("schedule") or []] or [20])
    matchups = []
    for m in j.get("schedule") or []:
        if (m.get("playoffTierType") or "NONE") != "NONE" or not m.get("home") or not m.get("away"):
            continue
        h, a = m["home"], m["away"]
        hc, ac = h.get("cumulativeScore") or {}, a.get("cumulativeScore") or {}
        if scoring_type == "points":
            hs, as_ = {"fpts": float(h.get("totalPoints") or 0)}, {"fpts": float(a.get("totalPoints") or 0)}
        else:
            hs, as_ = by_stat(hc), by_stat(ac)
        matchups.append(EspnMatchup(
            period=int(m.get("matchupPeriodId") or 0), home=int(h["teamId"]), away=int(a["teamId"]), winner=m.get("winner") or "UNDECIDED",
            home_score=hs, away_score=as_, home_wins=float(hc.get("wins") or 0), away_wins=float(hc.get("losses") or 0),
            ties=float(hc.get("ties") or 0)))

    return EspnLeague(
        league_id=str(league_id), year=year, name=str(st.get("name") or f"ESPN league {league_id}"),
        scoring_type=scoring_type, matchup_format=fmt, categories=cats, points_weights=weights, roster_slots=slots,
        playoff_teams=int(sched.get("playoffTeamCount") or max(1, len(teams) // 2)), regular_season_weeks=reg_weeks,
        period_weeks=period_weeks, observed_days={n: (min(d), max(d)) for n, d in observed.items()},
        final_day=status.get("finalScoringPeriod"), current_day=j.get("scoringPeriodId") or status.get("latestScoringPeriod"),
        current_period=status.get("currentMatchupPeriod"),
        teams=teams, matchups=matchups, unsupported=unsupported, notes=notes,
        acquisition=acquisition_rules(acq),
        rules=league_rules(st),
        trade={"deadline": datetime.fromtimestamp(trd["deadlineDate"] / 1000, timezone.utc).isoformat() if trd.get("deadlineDate") else None,
               "veto_votes": trd.get("vetoVotesRequired")})


def by_stat(cum: dict[str, Any]) -> dict[str, float]:
    out = {}
    for sid, v in (cum.get("scoreByStat") or {}).items():
        k = STAT_KEY.get(int(sid))
        if k and isinstance(v, dict) and v.get("score") is not None:
            out[k] = float(v["score"])
    return out


# ---------------------------------------------------------------- ownership ("sentiment")

OWNERSHIP_URL = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/fba/seasons/{year}/segments/0/leaguedefaults/3"


def fetch_ownership(year: int, limit: int = 1000, fetch=None) -> dict[str, dict[str, float]]:
    """Every player's ESPN-wide % owned, its change over the past week, and % started: the crowd's add/drop signal.
    Public (no league or cookies needed). Returns {espn player id: {...}}."""
    import json
    flt = json.dumps({"players": {"limit": limit, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}})
    if fetch is None:
        with httpx.Client(follow_redirects=True, timeout=20.0) as c:
            r = c.get(OWNERSHIP_URL.format(year=year), params={"view": "kona_player_info"},
                      headers={"User-Agent": "FantasyHoops/0.1", "Accept": "application/json", "X-Fantasy-Filter": flt})
            status, body = r.status_code, (r.json() if r.status_code == 200 else None)
    else:
        status, body = fetch(OWNERSHIP_URL.format(year=year), [("view", "kona_player_info")], {"X-Fantasy-Filter": flt})
    if status != 200 or not isinstance(body, dict):
        raise SourceError(f"ESPN ownership -> HTTP {status}")
    out = {}
    for row in body.get("players") or []:
        p = row.get("player") or {}
        own = p.get("ownership") or {}
        if p.get("id") is not None and own:
            out[str(p["id"])] = {"owned": float(own.get("percentOwned") or 0), "change": float(own.get("percentChange") or 0),
                                 "started": float(own.get("percentStarted") or 0),
                                 # ESPN fantasy eligibility (lineup slots 0–4 = PG, SG, SF, PF, C)
                                 "positions": [SLOT[x] for x in sorted(p.get("eligibleSlots") or []) if x in (0, 1, 2, 3, 4)]}
    return out


# ---------------------------------------------------------------- transactions (trades, adds, drops)

@dataclass
class EspnTransaction:
    external_id: str  # the trade proposal's id for trades (stable across accept/uphold), else the transaction id
    kind: str  # trade | add | drop | waiver
    status: str  # completed | in_review | vetoed (trades); completed (moves)
    teams: list[int]  # espn team ids involved
    items: list[dict[str, Any]]  # {espn_player_id, from_team, to_team, type}
    at: datetime | None
    period: int  # scoring period (day)


def _when(ms: Any) -> datetime | None:
    return datetime.fromtimestamp(ms / 1000, timezone.utc) if isinstance(ms, (int, float)) and ms > 0 else None


def fetch_live_scores(league_id: str, year: int, period: int, espn_s2: str | None = None, swid: str | None = None,
                      fetch: Fetch = http_fetch) -> list[dict[str, Any]]:
    """This matchup period's scores as ESPN shows them (real lineups, updated during games)."""
    cookies = {"espn_s2": espn_s2.strip(), "SWID": normalize_swid(swid)} if espn_s2 and swid else {}
    status, body = fetch(BASE.format(year=year, league=league_id), [("view", "mMatchupScore"), ("view", "mScoreboard")], cookies)
    if status != 200 or not isinstance(body, dict):
        raise EspnLeagueError(f"ESPN scoreboard: HTTP {status}", "unavailable")
    out = []
    for m in body.get("schedule") or []:
        if int(m.get("matchupPeriodId") or 0) != period or not m.get("home") or not m.get("away"):
            continue
        row = {}
        for side in ("home", "away"):
            x = m[side]
            live = x.get("cumulativeScoreLive") or x.get("cumulativeScore") or {}
            row[side] = {"espn_team": int(x["teamId"]), "fpts": float(x.get("totalPointsLive") if x.get("totalPointsLive") is not None else x.get("totalPoints") or 0),
                         "wins": float(live.get("wins") or 0), "losses": float(live.get("losses") or 0), "ties": float(live.get("ties") or 0),
                         "stats": by_stat(live)}
        out.append(row)
    return out


# ---------------------------------------------------------------- league activity feed (all teams' trades, adds, drops)

ACTIVITY_URL = BASE + "/communication/"
# messageTypeId → (kind, item type). The team is in "to", except trades (from/to per player) and 239 ("for").
ACTIVITY_TYPES = {178: ("add", "ADD"), 180: ("waiver", "ADD"), 179: ("drop", "DROP"), 181: ("drop", "DROP"), 239: ("drop", "DROP"),
                  244: ("trade", "TRADE")}


def fetch_activity(league_id: str, year: int, espn_s2: str | None = None, swid: str | None = None, fetch: Fetch | None = None,
                   page: int = 200, max_pages: int = 20) -> list[dict[str, Any]]:
    """ESPN's league activity feed (what its Recent Activity page shows), newest first, every page."""
    import json
    cookies = {"espn_s2": espn_s2.strip(), "SWID": normalize_swid(swid)} if espn_s2 and swid else {}
    topics: list[dict[str, Any]] = []
    for n in range(max_pages):
        flt = json.dumps({"topics": {"filterType": {"value": ["ACTIVITY_TRANSACTIONS"]}, "limit": page, "offset": n * page,
                                     "limitPerMessageSet": {"value": 25}, "sortMessageDate": {"sortPriority": 1, "sortAsc": False},
                                     "sortFor": {"sortPriority": 2, "sortAsc": False},
                                     "filterIncludeMessageTypeIds": {"value": sorted(ACTIVITY_TYPES)}}})
        url = ACTIVITY_URL.format(year=year, league=league_id)
        params = [("view", "kona_league_communication")]
        if fetch is None:
            with httpx.Client(follow_redirects=True, timeout=20.0) as c:
                r = c.get(url, params=params, cookies=cookies,
                          headers={"User-Agent": "FantasyHoops/0.1", "Accept": "application/json", "X-Fantasy-Filter": flt})
                status, body = r.status_code, (r.json() if r.status_code == 200 else None)
        else:
            status, body = fetch(url, params + [("filter", flt)], cookies)
        if status != 200 or not isinstance(body, dict):
            raise EspnLeagueError(f"ESPN league activity: HTTP {status}", "unavailable")
        got = body.get("topics") or []
        topics += got
        if len(got) < page:
            break
    return topics


def parse_activity(topics: list[dict[str, Any]]) -> list[EspnTransaction]:
    """One transaction per activity item: trades (each player with his from/to team) and adds/drops."""
    out = []
    for t in topics:
        msgs = [m for m in t.get("messages") or [] if m.get("messageTypeId") in ACTIVITY_TYPES and m.get("targetId")]
        if not msgs:
            continue
        at = _when(t.get("date"))
        if any(m["messageTypeId"] == 244 for m in msgs):
            items = [{"espn_player_id": int(m["targetId"]), "from_team": m.get("from") or None, "to_team": m.get("to") or None, "type": "TRADE"}
                     for m in msgs if m["messageTypeId"] == 244]
            teams = sorted({i["from_team"] for i in items if i["from_team"]} | {i["to_team"] for i in items if i["to_team"]})
            out.append(EspnTransaction(str(t.get("id")), "trade", "completed", teams, items, at, 0))
            continue
        items, team = [], None
        for m in msgs:
            kind, typ = ACTIVITY_TYPES[m["messageTypeId"]]
            tm = m.get("for") if m["messageTypeId"] == 239 else m.get("to")
            team = team or (tm if tm and tm > 0 else None)
            items.append({"espn_player_id": int(m["targetId"]), "from_team": tm if typ == "DROP" and tm and tm > 0 else None,
                          "to_team": tm if typ == "ADD" and tm and tm > 0 else None, "type": typ})
        kinds = {ACTIVITY_TYPES[m["messageTypeId"]][0] for m in msgs}
        kind = "waiver" if "waiver" in kinds else "add" if "add" in kinds else "drop"
        out.append(EspnTransaction(str(t.get("id")), kind, "completed", [team] if team else [], items, at, 0))
    return out
