"""League endpoints (brief §9, Phase 3): leagues, rosters, power rankings and team strength.
Reads our database only; roster changes re-run that league's team strength immediately (it takes well under a second)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import load_config
from ..db import FantasyTeam, League, Matchup, RosterEntry, TeamStrength
from ..engine.league import LeagueSettings, week_of
from ..engine.model import daily_breakdown, project_week
from ..engine.team_strength import matchup_odds
from ..engine.valuation import LOWER_IS_BETTER
from ..ingest.leagues import compute_team_strength, delete_league, league_calendar, load_model, settings_of
from ..ingest.recompute import eastern_today
from .main import current_run, db, iso
from .me import visitor_id
from .security import can_see

router = APIRouter(prefix="/api/leagues", tags=["leagues"])


def effective_settings(lg: League, scoring: str | None, cats: str | None, weights: str | None) -> LeagueSettings:
    """A league's own scoring. (The viewer's scoring only ever applied to the sample league, which is gone: D79.)"""
    return settings_of(lg)


def scoring_key(st: LeagueSettings) -> str:
    import json as _json
    return _json.dumps([st.scoring_type, st.matchup_format, st.categories, sorted(st.points_weights.items())])


def same_scoring(a: LeagueSettings, b: LeagueSettings) -> bool:
    return scoring_key(a) == scoring_key(b)


def public_source(lg: League) -> dict[str, Any] | None:
    """Where a synced league comes from. Never includes the stored cookies."""
    ext = lg.external or {}
    if not ext.get("platform"):
        return None
    return {k: ext.get(k) for k in ("platform", "league_id", "year", "synced_at", "private", "unsupported", "notes",
                                    "unmapped_players", "my_team_id", "acquisition", "trade", "rules", "current_period")}


def get_league(s: Session, league_id: int) -> League:
    """The league, if this browser may see it (it imported it, D79). Someone else's league looks exactly like a
    missing one."""
    lg = s.get(League, league_id)
    if lg is None or not can_see(lg):
        raise HTTPException(404, "league not found")
    return lg


def get_team(s: Session, league: League, team_id: int) -> FantasyTeam:
    t = s.get(FantasyTeam, team_id)
    if t is None or t.league_id != league.league_id:
        raise HTTPException(404, "team not found in this league")
    return t


def strength_rows(s: Session, league: League) -> list[TeamStrength]:
    """Team strength from the latest projection run that has it for this league."""
    run = current_run(s)
    rows = list(s.scalars(select(TeamStrength).where(TeamStrength.league_id == league.league_id, TeamStrength.run_id == run.run_id)))
    if not rows:
        compute_team_strength(s, league, eastern_today())
        rows = list(s.scalars(select(TeamStrength).where(TeamStrength.league_id == league.league_id, TeamStrength.run_id == run.run_id)))
    return rows


# ---------------------------------------------------------------- leagues

@router.get("")
def list_leagues(s: Session = Depends(db)) -> list[dict[str, Any]]:
    out = []
    for lg in s.scalars(select(League).order_by(League.league_id)):
        if not can_see(lg):
            continue
        st = settings_of(lg)
        teams = s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == lg.league_id).order_by(FantasyTeam.fantasy_team_id))
        out.append({"league_id": lg.league_id, "name": lg.name, "is_sample": lg.is_sample, "season": lg.season, "source": public_source(lg),
                    "num_teams": st.num_teams, "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
                    "lock_in": bool(st.lock_in), "teams": [{"team_id": t.fantasy_team_id, "name": t.name} for t in teams]})
    return out


@router.get("/{league_id}")
def league_detail(league_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                  s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    refreshing = refresh_rosters(s, lg)  # never waits: a stale league re-syncs in the background
    st = effective_settings(lg, scoring, cats, weights)
    teams = list(s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id).order_by(FantasyTeam.fantasy_team_id)))
    roster: dict[int, list[dict[str, Any]]] = {t.fantasy_team_id: [] for t in teams}
    for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)):
        roster[e.fantasy_team_id].append({"player_id": str(e.player_id), "slot": e.slot})
    ctx_weeks, _ = league_calendar(s, lg)
    today = eastern_today()
    cur = week_of(today, ctx_weeks)
    return {
        "league_id": lg.league_id, "name": lg.name, "is_sample": lg.is_sample, "season": lg.season, "refreshing": refreshing,
        "num_teams": st.num_teams, "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
        "follows_your_scoring": lg.is_sample,
        "source": public_source(lg),
        "settings": st.to_json(),
        "teams": [{"team_id": t.fantasy_team_id, "name": t.name, "punted_categories": t.punted_categories,
                   "roster": [{**e, "platform_slot": (t.external or {}).get("lineup", {}).get(e["player_id"])} for e in roster[t.fantasy_team_id]],
                   "logo": (t.external or {}).get("logo"), "abbrev": (t.external or {}).get("abbrev"),
                   "owners": (t.external or {}).get("owners") or [], "counts": (t.external or {}).get("counts")} for t in teams],
        "current_week": cur.number if cur else None,
        "weeks": [{"number": w.number, "start": w.start.isoformat(), "end": w.end.isoformat()} for w in ctx_weeks
                  if w.number <= st.regular_season_weeks],
    }


# ---------------------------------------------------------------- league activity (synced leagues)

_verdict_cache: dict[tuple, dict[str, Any]] = {}


@router.get("/{league_id}/activity")
def activity(league_id: int, kind: str = "all", team_id: int | None = None, limit: int = 200, s: Session = Depends(db)) -> dict[str, Any]:
    """Completed trades and adds/drops from the platform, newest first. kind: all | trades | moves."""
    from ..db import LeagueTransaction, Player
    lg = get_league(s, league_id)
    q = select(LeagueTransaction).where(LeagueTransaction.league_id == league_id)
    if kind == "trades":
        q = q.where(LeagueTransaction.kind == "trade")
    elif kind == "moves":
        q = q.where(LeagueTransaction.kind != "trade")
    rows = [x for x in s.scalars(q) if team_id is None or team_id in (x.team_ids or [])]
    rows.sort(key=lambda x: (x.happened_at.isoformat() if x.happened_at else "", x.scoring_day), reverse=True)
    rows = rows[:limit]
    ids = {i.get("player_id") for x in rows for i in x.items if i.get("player_id")}
    names = {p.player_id: p.full_name for p in s.scalars(select(Player).where(Player.player_id.in_(ids)))} if ids else {}
    teams = {t.fantasy_team_id: t.name for t in s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id))}
    # Who is winning each trade today (engine verdict), cached per projection run and rosters.
    trades = [x for x in rows if x.kind == "trade"]
    verdicts: dict[str, Any] = {}
    if trades:
        from ..ingest.trades import past_trade_verdicts
        run = current_run(s)
        sig = hash(tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))
        key = (run.run_id, league_id, sig, tuple(x.external_id for x in trades))
        if key not in _verdict_cache:
            _verdict_cache[key] = past_trade_verdicts(s, lg, trades)
            if len(_verdict_cache) > 16:
                _verdict_cache.pop(next(iter(_verdict_cache)))
        verdicts = _verdict_cache[key]
    return {
        "source": public_source(lg),
        "items": [{
            "id": x.external_id, "kind": x.kind, "status": x.status, "at": iso(x.happened_at) if x.happened_at else None,
            "day": x.scoring_day, "teams": [{"team_id": t, "name": teams.get(t)} for t in x.team_ids or []],
            "players": [{"player_id": str(i["player_id"]) if i.get("player_id") else None, "name": names.get(i.get("player_id")),
                         "type": i.get("type"), "from_team": i.get("from_team"), "to_team": i.get("to_team")} for i in x.items],
            "verdict": verdicts.get(x.external_id),
        } for x in rows],
    }


# ---------------------------------------------------------------- platform sync

class EspnImport(BaseModel):
    league: str = Field(min_length=1, max_length=200, description="ESPN league link or ID")
    espn_s2: str | None = Field(None, max_length=2000)
    swid: str | None = Field(None, max_length=100)


def espn_league_id(text: str) -> str:
    import re
    t = text.strip()
    if re.fullmatch(r"\d{3,12}", t):
        return t
    m = re.search(r"[?&]leagueId=(\d{3,12})", t, re.I)
    if not m:
        raise HTTPException(422, "No ESPN league ID in that link. It looks like ...?leagueId=12345678")
    return m.group(1)


def _sync(s: Session, league_id: str, espn_s2: str | None, swid: str | None, owner: str | None) -> dict[str, Any]:
    from ..ingest.espn_league import sync_espn
    from ..sources.espn_fantasy import EspnLeagueError
    if bool(espn_s2) != bool(swid):
        raise HTTPException(422, "Private leagues need both espn_s2 and SWID")
    try:
        out = sync_espn(s, league_id, espn_s2 or None, swid or None, owner=owner)
    except EspnLeagueError as e:
        raise HTTPException(403 if e.kind == "private" else 404 if e.kind == "not_found" else 502,
                            {"kind": e.kind, "message": str(e)}) from e
    except ValueError as e:
        raise HTTPException(422, {"kind": "unsupported", "message": str(e)}) from e
    _power_cache.clear()
    out.pop("strength", None)
    return out


MAX_LEAGUES_PER_VISITOR = 10


def _room_for_one_more(s: Session, vid: str, platform: str, ext_id: str) -> None:
    mine = [lg for lg in s.scalars(select(League).where(League.owner_visitor_id == vid))]
    again = any((lg.external or {}).get("platform") == platform and str((lg.external or {}).get("league_id")) == ext_id for lg in mine)
    if not again and len(mine) >= MAX_LEAGUES_PER_VISITOR:
        raise HTTPException(409, f"You can import up to {MAX_LEAGUES_PER_VISITOR} leagues. Remove one first.")


@router.post("/import/espn", status_code=201)
def import_espn(body: EspnImport, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    lid = espn_league_id(body.league)
    _room_for_one_more(s, vid, "espn", lid)
    return _sync(s, lid, body.espn_s2, body.swid, vid)


class SleeperLookup(BaseModel):
    username: str = Field(min_length=1, max_length=64)


class SleeperImport(BaseModel):
    league: str = Field(min_length=1, max_length=200, description="Sleeper league link or ID")
    username: str | None = Field(None, max_length=64, description="the Sleeper username, to find your team")


def sleeper_league_id(text: str) -> str:
    import re
    t = text.strip()
    if re.fullmatch(r"\d{6,25}", t):
        return t
    m = re.search(r"sleeper\.(?:com|app)/leagues/(\d{6,25})", t, re.I)
    if not m:
        raise HTTPException(422, "No Sleeper league ID in that. It looks like sleeper.com/leagues/1234567890...")
    return m.group(1)


def _sleeper_error(e: Exception) -> HTTPException:
    kind = getattr(e, "kind", "unavailable")
    return HTTPException(404 if kind in ("not_found", "not_basketball") else 502, {"kind": kind, "message": str(e)})


@router.post("/import/sleeper/lookup")
def sleeper_lookup(body: SleeperLookup) -> dict[str, Any]:
    """A Sleeper user's basketball leagues this season, to pick one to import."""
    from ..sources.sleeper import SleeperError, user_leagues
    season = load_config()["season"]["current"][:4]
    try:
        return {"username": body.username.strip(), "leagues": user_leagues(body.username, season)}
    except SleeperError as e:
        raise _sleeper_error(e) from e


def _sync_sleeper(s: Session, league_id: str, username: str | None, owner: str | None) -> dict[str, Any]:
    from ..ingest.sleeper_league import sync_sleeper
    from ..sources.sleeper import SleeperError
    try:
        out = sync_sleeper(s, league_id, (username or "").strip() or None, owner=owner)
    except SleeperError as e:
        raise _sleeper_error(e) from e
    except ValueError as e:
        raise HTTPException(422, {"kind": "unsupported", "message": str(e)}) from e
    _power_cache.clear()
    out.pop("strength", None)
    return out


@router.post("/import/sleeper", status_code=201)
def import_sleeper(body: SleeperImport, vid: str = Depends(visitor_id), s: Session = Depends(db)) -> dict[str, Any]:
    lid = sleeper_league_id(body.league)
    _room_for_one_more(s, vid, "sleeper", lid)
    return _sync_sleeper(s, lid, body.username, vid)


@router.post("/{league_id}/sync")
def resync(league_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    ext = lg.external or {}
    if ext.get("platform") == "sleeper":
        return _sync_sleeper(s, ext["league_id"], ext.get("username"), lg.owner_visitor_id)
    if ext.get("platform") != "espn":
        raise HTTPException(409, "only synced leagues can be re-synced")
    return _sync(s, ext["league_id"], None, None, lg.owner_visitor_id)


@router.delete("/{league_id}")
def remove_league(league_id: int, s: Session = Depends(db)) -> dict[str, Any]:
    """Remove a league and everything stored with it, including a private league's ESPN cookies."""
    lg = get_league(s, league_id)
    delete_league(s, lg)
    _power_cache.clear()
    return {"deleted": league_id}


# ---------------------------------------------------------------- power rankings & team strength

_power_cache: dict[tuple, dict[str, Any]] = {}


@router.get("/{league_id}/power-rankings")
def power_rankings(league_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                   s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    team_rows = list(s.scalars(select(FantasyTeam).where(FantasyTeam.league_id == league_id)))
    names = {t.fantasy_team_id: t.name for t in team_rows}
    platform = {t.fantasy_team_id: {"record": (t.external or {}).get("record"), "seed": (t.external or {}).get("seed"),
                                    "logo": (t.external or {}).get("logo"), "owners": (t.external or {}).get("owners") or []}
                for t in team_rows if t.external}
    cfg = load_config()
    head = {"data_as_of": iso(run.data_as_of), "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
            "playoff_teams": st.playoff_teams, "regular_season_weeks": st.regular_season_weeks,
            "configured_weights": {k: cfg["power_rankings"][k] for k in ("record", "all_play", "projected")},
            "strength_sd_share": cfg["simulation"]["strength_sd_share"],
            "source": public_source(lg)}
    parts = lambda p: {"record_pct": round(p.get("record_pct", 0.0), 4), "all_play_pct": round(p.get("all_play_pct", 0.0), 4),  # noqa: E731
                       "projected": round(p.get("projected", 0.0), 4)}
    if same_scoring(st, settings_of(lg)):  # the league's own scoring: the nightly stored results
        rows = sorted(strength_rows(s, lg), key=lambda r: r.power_rank)
        w = rows[0].detail["power"] if rows else {}
        return {**head, "sims": load_config()["simulation"]["sims"],
                "weights": {k: round(w.get(f"w_{k}", 0.0), 3) for k in ("record", "all_play", "projected")},
                "teams": [{
                    "team_id": r.fantasy_team_id, "name": names[r.fantasy_team_id], "power_rank": r.power_rank,
                    "power_score": r.power_score, "record": r.record, "all_play": r.all_play_record,
                    "projected_strength": r.detail["power"]["projected"], "exp_cat_wins": r.exp_cat_wins_vs_league,
                    "playoff_pct": r.playoff_pct, "exp_seed": r.exp_seed, "exp_final_wins": r.exp_final_wins,
                    "seed_dist": r.detail.get("seed_dist"), "points_for": r.detail.get("points_for"),
                    "parts": parts(r.detail["power"]), "platform": platform.get(r.fantasy_team_id),
                } for r in rows]}
    # The viewer's scoring for the sample league: computed on demand (fewer sims), cached per run + scoring + rosters.
    from ..engine.model import league_strength
    roster_sig = hash(tuple(sorted((e.fantasy_team_id, e.player_id) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))
    key = (run.run_id, league_id, scoring_key(st), roster_sig)
    if key not in _power_cache:
        m = load_model(s, lg, eastern_today(), settings=st)
        ls = league_strength(m, cfg["simulation"]["trade_sims"], cfg["simulation"]["seed"])
        teams = []
        for rank, t in enumerate(ls.order, start=1):
            p = ls.power[t]
            teams.append({
                "team_id": t, "name": names[t], "power_rank": rank, "power_score": round(p["score"], 4),
                "record": m.records[t], "all_play": m.all_play[t], "projected_strength": p["projected"],
                "exp_cat_wins": round(ls.projected[t] * (len(m.cats) if m.each_category else 1), 4),
                "playoff_pct": ls.sim.playoff_pct[t] if ls.sim else None, "exp_seed": ls.sim.exp_seed[t] if ls.sim else None,
                "exp_final_wins": ls.sim.exp_final_wins[t] if ls.sim else None,
                "seed_dist": ls.sim.seed_dist[t] if ls.sim else None, "points_for": m.points_for.get(t),
                "parts": parts(p), "platform": platform.get(t),
            })
        w = ls.power[ls.order[0]] if ls.order else {}
        _power_cache[key] = {"sims": cfg["simulation"]["trade_sims"],
                             "weights": {k: round(w.get(f"w_{k}", 0.0), 3) for k in ("record", "all_play", "projected")},
                             "teams": teams}
        if len(_power_cache) > 32:
            _power_cache.pop(next(iter(_power_cache)))
    return {**head, **_power_cache[key]}


_waiver_cache: dict[tuple, dict[str, Any]] = {}


_refreshing: set[int] = set()
_refresh_lock = __import__("threading").Lock()


def refresh_rosters(s: Session, lg: League, max_age_minutes: float | None = None) -> bool:
    """Keep a synced league's rosters fresh without making anyone wait (D69): requests always answer from the stored
    rosters; when those are older than a few minutes, one background re-sync starts (the scheduler also re-syncs every
    `league_sync_minutes`). A failed refresh keeps the last sync."""
    ext = lg.external or {}
    if ext.get("platform") not in ("espn", "sleeper") or not ext.get("synced_at"):
        return False
    from datetime import datetime, timezone
    max_age = max_age_minutes if max_age_minutes is not None else float(load_config()["schedule"].get("roster_stale_minutes", 3))
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(ext["synced_at"])).total_seconds() / 60
    if age <= max_age:
        return lg.league_id in _refreshing
    with _refresh_lock:
        if lg.league_id in _refreshing:
            return True
        _refreshing.add(lg.league_id)
    espn_id, league_id, platform, username = ext["league_id"], lg.league_id, ext.get("platform"), ext.get("username")

    def work() -> None:
        try:
            from ..db import session_scope
            from ..ingest.espn_league import sync_espn
            from ..ingest.sleeper_league import sync_sleeper
            with session_scope() as s2:
                if platform == "sleeper":
                    sync_sleeper(s2, espn_id, username)
                else:
                    sync_espn(s2, espn_id)
            from .warm import warm_league
            warm_league(league_id)
        except Exception:  # noqa: BLE001 - the stored rosters keep serving
            pass
        finally:
            with _refresh_lock:
                _refreshing.discard(league_id)
    __import__("threading").Thread(target=work, daemon=True, name=f"roster-refresh-{league_id}").start()
    return True


_flight_lock = __import__("threading").Lock()
_flights: dict[tuple, Any] = {}


def single_flight(cache: dict, key: tuple, compute: Any, limit: int = 32) -> Any:
    """Cached per key; concurrent requests for a key that's being computed wait for that one result instead of
    computing it again (D70: a page load during the background warm-up doesn't double the work)."""
    if key in cache:
        return cache[key]
    with _flight_lock:
        lock = _flights.setdefault(key, __import__("threading").Lock())
    with lock:
        if key not in cache:
            cache[key] = compute()
            while len(cache) > limit:
                cache.pop(next(iter(cache)))
    with _flight_lock:
        _flights.pop(key, None)
    return cache[key]


@router.get("/{league_id}/teams/{team_id}/waivers")
def waivers(league_id: int, team_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
            s: Session = Depends(db)) -> dict[str, Any]:
    """Pickups, this week's streamers and drop candidates for one team (see ingest/waivers.py)."""
    from ..ingest.waivers import waiver_report
    lg = get_league(s, league_id)
    get_team(s, lg, team_id)
    refresh_rosters(s, lg)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    key = (run.run_id, league_id, team_id, scoring_key(st), roster_signature(s, league_id), eastern_today())
    return single_flight(_waiver_cache, key, lambda: {"data_as_of": iso(run.data_as_of), **waiver_report(s, lg, team_id, settings=st)})


@router.get("/{league_id}/teams/{team_id}/strength")
def team_strength(league_id: int, team_id: int, scoring: str | None = None, cats: str | None = None, weights: str | None = None,
                  s: Session = Depends(db)) -> dict[str, Any]:
    lg = get_league(s, league_id)
    get_team(s, lg, team_id)
    st = effective_settings(lg, scoring, cats, weights)
    run = current_run(s)
    key = (run.run_id, league_id, team_id, scoring_key(st), roster_signature(s, league_id), eastern_today())
    return single_flight(_strength_cache, key, lambda: _team_strength(s, lg, team_id, st, run))


_strength_cache: dict[tuple, dict[str, Any]] = {}


def _so_far(m: Any, team: int, week: Any) -> dict[str, float] | None:
    """Real totals from the week's days already played (None before the week starts)."""
    if week is not m.current_week:
        return None
    if m.settings.lock_in and m.weights:  # lock-in (D75): the platform's own total so far (locked + latest scores)
        return {"fpts": round(m.board_teams.get(team, 0.0), 2)} if m.board_teams else None
    a = m.partial.get(team) or {}
    out = {k: round(float(v), 2) for k, v in a.items() if not k.startswith("_")}
    if m.weights:
        from ..engine.valuation import PROJ_KEY
        out["fpts"] = round(sum(out.get(PROJ_KEY.get(k, k), 0.0) * w for k, w in m.weights.items()), 2)
    return out


def lockin_rows(m: Any, tw: Any) -> list[dict[str, Any]]:
    """A lock-in week, player by player (D75): starters by expected locked score, then the bench."""
    rows = []
    for pid, d in (tw.detail.get("lockin") or {}).items():
        p = m.players[pid]
        rows.append({"player_id": str(pid), "name": p.name, "nba_team": p.nba_team, "injury_status": p.injury_status, **d})
    rows.sort(key=lambda r: (r["slot"] is None, -r["value"]))
    return rows


def roster_signature(s: Session, league_id: int) -> int:
    return hash(tuple(sorted((e.fantasy_team_id, e.player_id, e.slot) for e in s.scalars(select(RosterEntry).where(RosterEntry.league_id == league_id)))))


def _team_strength(s: Session, lg: League, team_id: int, st: LeagueSettings, run: Any) -> dict[str, Any]:
    m = load_model(s, lg, eastern_today(), finalize=False, settings=st)
    week = m.remaining_weeks[0] if m.remaining_weeks else None
    if week is None:
        raise HTTPException(409, "the regular season is over")
    # This week for every team: real stats from days already played + projection for the rest.
    proj = {t: project_week(m, m.rosters[t], week, m.partial.get(t) if week is m.current_week else None) for t in m.team_ids}
    mine = proj[team_id]
    keys = m.keys
    ranks = {}
    for k in keys:
        vals = [p.mean[k] for p in proj.values()]
        ranks[k] = sum(1 for v in vals if (v < mine.mean[k] if k in LOWER_IS_BETTER else v > mine.mean[k])) + 1

    opp_id = next((b if a == team_id else a for a, b in m.schedule.get(week.number, []) if team_id in (a, b)), None)
    vs_all = []
    for t in m.team_ids:
        if t == team_id:
            continue
        o = matchup_odds(mine, proj[t], st.scoring_type, m.cats)
        vs_all.append({"team_id": t, "name": m.team_names[t], "exp_cat_wins": round(o.exp_cat_wins, 3),
                       "p_win": round(o.p_win, 4), "cat_probs": {k: round(v, 4) for k, v in o.cat_probs.items()}})
    daily = mine.detail.get("daily", {})
    next_day = next((d for d in sorted(daily) if daily[d]), None)
    start = max(week.start, m.as_of)
    sr = next((r for r in strength_rows(s, lg) if r.fantasy_team_id == team_id), None) if same_scoring(st, settings_of(lg)) else None
    return {
        "data_as_of": iso(run.data_as_of),
        "scoring_type": st.scoring_type, "matchup_format": st.matchup_format,
        "team": {"team_id": team_id, "name": m.team_names[team_id]},
        "week": {"number": week.number, "start": week.start.isoformat(), "end": week.end.isoformat(),
                 "projected_from": start.isoformat(), "days_played": len([d for d in week.days() if d < start])},
        "projection": {"mean": {k: round(v, 4) for k, v in mine.mean.items()},
                       "sd": {k: round(v ** 0.5, 4) for k, v in mine.var.items()},
                       "games": round(mine.detail["games"], 2), "ranks": ranks},
        "league_week": {str(t): {k: round(p.mean[k], 4) for k in keys} for t, p in proj.items()},
        "opponent": next((v for v in vs_all if v["team_id"] == opp_id), None),
        # Day by day, player by player (D70): what the weekly projection above is made of.
        "daily": {"me": daily_breakdown(m, m.rosters[team_id], week),
                  "opp": daily_breakdown(m, m.rosters[opp_id], week) if opp_id is not None else None,
                  "so_far": {"me": _so_far(m, team_id, week), "opp": _so_far(m, opp_id, week) if opp_id is not None else None}},
        "vs_all": vs_all,
        "lockin": ({"me": lockin_rows(m, mine), "opp": lockin_rows(m, proj[opp_id]) if opp_id is not None else None,
                    "so_far": {"me": _so_far(m, team_id, week), "opp": _so_far(m, opp_id, week) if opp_id is not None else None}}
                   if st.lock_in and m.weights else None),
        "lineup": {"day": next_day.isoformat() if next_day else None,
                   "slots": {str(pid): slot for pid, slot in (daily.get(next_day, {}) if next_day else {}).items()},
                   "expected_starts": {str(k): round(v, 2) for k, v in mine.detail.get("starts", {}).items()}},
        "season": {"record": sr.record if sr else None, "all_play": sr.all_play_record if sr else None,
                   "playoff_pct": sr.playoff_pct if sr else None, "exp_seed": sr.exp_seed if sr else None,
                   "power_rank": sr.power_rank if sr else None},
    }
